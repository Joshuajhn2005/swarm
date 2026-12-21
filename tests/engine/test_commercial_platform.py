"""Comprehensive tests for P1-P4 commercial capabilities."""

import base64
from contextlib import contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import time

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect
from websockets.sync.client import connect

from apps.coordinator.engine.job_store import JobStore
from apps.coordinator.engine.protocol import (
    DTYPE_UINT16,
    DTYPE_UINT8,
    BinaryProtocolError,
    decode_result_frame,
    encode_result_frame,
)
from apps.coordinator.engine.resources import ResourceManager
from apps.coordinator.engine.scheduler import HeterogeneousScheduler
from apps.coordinator.engine.service import CONVOLUTION, EngineService, KERNEL, MONTE_CARLO
from apps.coordinator.engine.verification import (
    reference_convolution_tile,
    reference_mandelbrot_tile,
    reference_monte_carlo_tile,
)
from benchmarks import lan_probe as probe
from swarm import SwarmClient

ROOT = Path(__file__).resolve().parents[2]
HEADERS = {"origin": "http://testserver"}


@pytest.fixture
def session(monkeypatch, tmp_path):
    store = JobStore(tmp_path / "commercial.sqlite3")
    monkeypatch.setattr(probe, "recent_reports", probe.deque(maxlen=100))
    monkeypatch.setattr(probe, "engine", EngineService(store=store))
    monkeypatch.setattr(probe, "JOB_ID", None)
    monkeypatch.setattr(probe, "active_connections", set())
    monkeypatch.setattr(probe, "worker_sockets", {})
    monkeypatch.setattr(probe, "worker_kernels", {})
    monkeypatch.setattr(probe, "completed_results", {})
    monkeypatch.setattr(probe, "report", probe.LanReport())
    monkeypatch.setattr(probe, "scheduler", probe.BatchScheduler("single"))
    monkeypatch.setattr(probe, "resources", ResourceManager(max_workers_per_participant=4))
    monkeypatch.setattr(probe, "rate_limiter", probe.SlidingWindowRateLimiter())
    monkeypatch.setattr(probe, "benchmark_started_at", None)
    monkeypatch.setattr(probe, "benchmark_elapsed", None)
    with TestClient(probe.app, client=("127.0.0.1", 50000)) as host:
        host.headers["x-host-token"] = probe.HOST_TOKEN
        yield host


def _join(ws, kernels=None, backend="cpu", nonce=None, capabilities=None):
    payload = {
        "join_token": probe.JOIN_TOKEN,
        "slots": 1,
        "kernels": kernels or [KERNEL, MONTE_CARLO, CONVOLUTION],
        "backend": backend,
    }
    if nonce:
        payload["participant_nonce"] = nonce
    if capabilities:
        payload["capabilities"] = capabilities
    ws.send_json(probe.message("worker.hello", **payload))
    msg = ws.receive_json()
    assert msg["type"] == "worker.accepted"
    return msg["payload"]["worker_id"]


def test_cross_language_reference_verification():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required for cross-language kernel checks")

    # 1. Monte Carlo reference parity (Python vs JS)
    mc_tile = {"image_width": 129, "image_height": 73, "x": 64, "y": 8, "width": 17, "height": 11, "max_iterations": 32}
    py_mc = reference_monte_carlo_tile(mc_tile)
    js_mc = json.loads(
        subprocess.check_output(
            [
                node,
                "--input-type=module",
                "-e",
                f"import {{monteCarloTile}} from {(ROOT / 'packages/compute-kernels/monte-carlo.mjs').as_uri()!r};"
                "const t = JSON.parse(process.argv[1]); console.log(JSON.stringify(Array.from(monteCarloTile(t))));",
                json.dumps(mc_tile),
            ],
            text=True,
        )
    )
    assert py_mc == js_mc

    # 2. Convolution reference parity (Python vs JS) for both grayscale and RGBA with negative weights
    for channels in (1, 4):
        w, h, ksize = 13, 9, 5
        patch_w, patch_h = w + ksize - 1, h + ksize - 1
        patch = bytes((i * 37) & 0xFF for i in range(patch_w * patch_h * channels))
        conv_tile = {
            "image_width": 80,
            "image_height": 60,
            "x": 64,
            "y": 0,
            "width": w,
            "height": h,
            "channels": channels,
            "kernel_size": ksize,
            "weights": [
                0, -1, 0, -1, 0,
                -1, 2, 4, 2, -1,
                0, 4, 8, 4, 0,
                -1, 2, 4, 2, -1,
                0, -1, 0, -1, 0,
            ],
            "divisor": 16,
            "bias": 12,
            "patch_b64": base64.b64encode(patch).decode("ascii"),
        }
        py_conv = reference_convolution_tile(conv_tile)
        js_conv = json.loads(
            subprocess.check_output(
                [
                    node,
                    "--input-type=module",
                    "-e",
                    f"import {{convolutionTile}} from {(ROOT / 'packages/compute-kernels/convolution.mjs').as_uri()!r};"
                    "const t = JSON.parse(process.argv[1]); console.log(JSON.stringify(Array.from(convolutionTile(t))));",
                    json.dumps(conv_tile),
                ],
                text=True,
            )
        )
        assert py_conv == js_conv


def test_resource_intelligence_backend_selection_and_budgets():
    now = 100.0
    rm = ResourceManager(clock=lambda: now, max_workers_per_participant=2)
    assert rm.can_accept_worker("dev1")[0]
    rm.register_worker(
        worker_id="w1",
        participant_id="dev1",
        peer="host",
        kernels=[MONTE_CARLO],
        preferred_backend="webgpu",
        capabilities={"processors": 8, "webgpu_adapter": "available"},
    )
    rm.register_worker(worker_id="w2", participant_id="dev1", peer="host", kernels=[MONTE_CARLO], preferred_backend="cpu")
    assert not rm.can_accept_worker("dev1")[0]

    # Measure CPU faster than WebGPU for a kernel -> ResourceManager selects CPU under 'auto'.
    rm.record_commit(worker_id="w1", kernel=MONTE_CARLO, backend="cpu", tile_count=1, pixels=4096, duration_s=0.010, compute_ms=5.0, now=100.0)
    rm.record_commit(worker_id="w1", kernel=MONTE_CARLO, backend="webgpu", tile_count=1, pixels=4096, duration_s=0.050, compute_ms=40.0, now=100.0)
    selected = rm.select_backend(worker_id="w1", kernel=MONTE_CARLO, policy="auto", gpu_kernels=frozenset({MONTE_CARLO}), now=101.0)
    assert selected == "cpu"


def test_straggler_detection_and_speculative_backup():
    now = 0.0
    engine = EngineService(clock=lambda: now, lease_ms=30000)
    scheduler = HeterogeneousScheduler("adaptive")
    engine.on_worker_join("fast", [KERNEL], 1)
    engine.on_worker_join("slow", [KERNEL], 1)
    job = engine.create_job({"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16}, scheduling="adaptive")
    jid = job["job_id"]

    # Fast worker typically finishes in 50ms
    scheduler.observe("fast", 1, 0.05, sampled_at=0.0)
    scheduler.observe("slow", 1, 0.05, sampled_at=0.0)
    slow_task = engine.claim_batch("slow", 1, 0.0)[0]["payload"]
    now = 5.0  # exceeds straggler threshold (min 3.0s)
    stragglers = scheduler.detect_stragglers(engine.active_assignments(jid), now)
    assert len(stragglers) == 1
    backup = engine.claim_speculative_backup("fast", slow_task["task_id"], now)["payload"]
    assert backup["attempt_id"] != slow_task["attempt_id"]

    # Fast backup commits first; slow straggler is rejected as stale.
    ack_fast = engine.on_worker_result(
        "fast",
        {"job_id": jid, "task_id": backup["task_id"], "attempt_id": backup["attempt_id"], "iterations": [1] * 4096, "compute_ms": 1.0},
        5.1,
    )
    assert ack_fast["payload"]["status"] == "committed"
    ack_slow = engine.on_worker_result(
        "slow",
        {"job_id": jid, "task_id": slow_task["task_id"], "attempt_id": slow_task["attempt_id"], "iterations": [2] * 4096, "compute_ms": 1.0},
        5.2,
    )
    assert ack_slow["payload"]["status"] == "stale"
    assert engine.get_image(jid)[:4] == [1, 1, 1, 1]


def test_binary_protocol_roundtrip_and_security_bounds():
    vals = [i % 4096 for i in range(4096)]
    frame = encode_result_frame(
        [{"job_id": "j1", "task_id": "t1", "attempt_id": "a1", "values": vals, "compute_ms": 2.5, "backend": "cpu"}],
        dtype=DTYPE_UINT16,
    )
    is_batch, decoded = decode_result_frame(frame)
    assert not is_batch
    assert decoded[0]["payload"]["iterations"] == vals
    assert decoded[0]["payload"]["backend"] == "cpu"

    with pytest.raises(BinaryProtocolError):
        decode_result_frame(b"BAD!" + frame[4:])
    with pytest.raises(BinaryProtocolError):
        decode_result_frame(frame[:-2])


def test_multi_job_priority_queue_convolution_and_binary_ws(session):
    assert session.get("/healthz").json()["status"] == "ok"
    assert session.get("/readyz").json()["status"] == "ready"
    assert session.get("/api/v1/kernels").status_code == 200

    with session.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        wid = _join(ws, capabilities={"processors": 4, "webgpu_adapter": "unavailable"})
        res = session.get("/api/v1/resources").json()
        assert res["connected_workers"] == 1
        assert res["workers"][0]["capabilities"]["processors"] == 4

        # Submit 3 jobs concurrently: running job (64x64), low priority (10), high priority (95) convolution!
        j1 = session.post("/api/v1/jobs", json={"kernel": KERNEL, "size": 64, "iterations": 8, "scheduling": "single"}).json()
        assert j1["queue_position"] == 0

        img_w, img_h = 70, 50
        src_pixels = bytes((i * 13) & 0xFF for i in range(img_w * img_h))
        j_low = session.post("/api/v1/jobs", json={"kernel": KERNEL, "size": 64, "iterations": 8, "priority": 10}).json()
        j_high = session.post(
            "/api/v1/jobs",
            json={
                "kernel": CONVOLUTION,
                "scheduling": "single",
                "priority": 95,
                "verify": "spot_check",
                "input": {
                    "image_width": img_w,
                    "image_height": img_h,
                    "channels": 1,
                    "preset": "sharpen_3x3",
                    "pixels_b64": base64.b64encode(src_pixels).decode("ascii"),
                },
            },
        ).json()
        assert j_low["status"] == "queued"
        assert j_high["status"] == "queued"
        assert session.get("/api/v1/jobs").json()["queue_depth"] == 2

        # Cancel the low-priority queued job without interrupting j1 or closing worker socket!
        assert session.post(f"/api/v1/jobs/{j_low['job_id']}/cancel").json()["status"] == "cancelled"

        # Complete j1 using an SWB1 binary WebSocket frame!
        ws.send_json(probe.message("worker.ready", worker_id=wid, free_slots=1))
        t1 = ws.receive_json()["payload"]
        vals1 = reference_mandelbrot_tile(t1["input"])
        ws.send_bytes(
            encode_result_frame(
                [{
                    "job_id": t1["job_id"],
                    "task_id": t1["task_id"],
                    "attempt_id": t1["attempt_id"],
                    "values": vals1,
                    "compute_ms": 1.5,
                    "backend": "cpu",
                }],
                dtype=DTYPE_UINT16,
            )
        )
        assert ws.receive_json()["payload"]["status"] == "committed"

        # j_high (convolution.v1) should now be automatically promoted!
        assert session.get(f"/api/v1/jobs/{j_high['job_id']}").json()["job"]["queue_position"] == 0
        for _ in range(2):
            ws.send_json(probe.message("worker.ready", worker_id=wid, free_slots=1))
            msg = ws.receive_json()
            assert msg["v"] == 2
            task = msg["payload"]
            out_bytes = reference_convolution_tile(task["input"])
            ws.send_bytes(
                encode_result_frame(
                    [{
                        "job_id": task["job_id"],
                        "task_id": task["task_id"],
                        "attempt_id": task["attempt_id"],
                        "values": out_bytes,
                        "compute_ms": 2.0,
                        "backend": "cpu",
                    }],
                    dtype=DTYPE_UINT8,
                )
            )
            assert ws.receive_json()["payload"]["status"] == "committed"

        # Both historical j1 and completed j_high results are retrievable!
        r1 = session.get(f"/api/v1/jobs/{j1['job_id']}/result")
        assert r1.status_code == 200
        assert r1.content == struct.pack(f"<{len(vals1)}H", *vals1)

        r_high = session.get(f"/api/v1/jobs/{j_high['job_id']}/result")
        assert r_high.status_code == 200
        assert len(r_high.content) == img_w * img_h
        assert r_high.headers["X-Encoding"] == "uint8"
        final = session.get(f"/api/v1/jobs/{j_high['job_id']}").json()
        timing = final["workers"][0]["timing"]
        assert timing["spot_check_samples"] == final["report"]["spot_checked_tiles"] > 0
        assert timing["spot_check_ms"] > 0 and timing["sqlite_tile_write_samples"] == 2


def test_scoped_tokens_rate_limit_and_spot_check_quarantine(session):
    # Scoped token enforcement
    read_tok = session.post("/api/v1/tokens", json={"name": "reader", "scopes": ["jobs:read", "resources:read"], "rate_limit_per_min": 5}).json()
    write_tok = session.post("/api/v1/tokens", json={"name": "writer", "scopes": ["jobs:read", "jobs:write"], "rate_limit_per_min": 20}).json()
    assert session.get("/api/v1/resources", headers={"x-host-token": read_tok["token"]}).status_code == 200
    assert session.post("/api/v1/jobs", json={"kernel": KERNEL, "size": 64, "iterations": 8}, headers={"x-host-token": read_tok["token"]}).status_code == 403

    # Rate limit check (5 requests/min)
    for _ in range(4):
        assert session.get("/api/v1/resources", headers={"x-host-token": read_tok["token"]}).status_code == 200
    limited = session.get("/api/v1/resources", headers={"x-host-token": read_tok["token"]})
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers

    # Token revocation
    assert session.delete(f"/api/v1/tokens/{read_tok['token_id']}").status_code == 200
    assert session.get("/api/v1/resources", headers={"x-host-token": read_tok["token"]}).status_code == 403

    # Malicious worker spot-check detection and quarantine
    with session.websocket_connect("/ws/worker", headers=HEADERS) as bad_ws, \
            session.websocket_connect("/ws/worker", headers=HEADERS) as good_ws:
        bad_id = _join(bad_ws)
        good_id = _join(good_ws)
        job = session.post(
            "/api/v1/jobs",
            json={"kernel": KERNEL, "size": 64, "iterations": 16, "scheduling": "single", "verify": "spot_check"},
            headers={"x-host-token": write_tok["token"]},
        ).json()
        bad_ws.send_json(probe.message("worker.ready", worker_id=bad_id, free_slots=1))
        task = bad_ws.receive_json()["payload"]
        # Plausible in-range values (0..16) that fail mathematical verification!
        bad_ws.send_json(probe.message("task.result", job_id=task["job_id"], task_id=task["task_id"], attempt_id=task["attempt_id"], iterations=[0] * 4096, compute_ms=1.0))
        ack = bad_ws.receive_json()
        assert ack["payload"]["status"] == "rejected"
        with pytest.raises(WebSocketDisconnect):
            bad_ws.receive_json()
        assert probe.resources.workers[bad_id].quarantined is True

        # Healthy worker retries and completes the tile!
        good_ws.send_json(probe.message("worker.ready", worker_id=good_id, free_slots=1))
        retry = good_ws.receive_json()["payload"]
        good_vals = reference_mandelbrot_tile(retry["input"])
        good_ws.send_json(probe.message("task.result", job_id=retry["job_id"], task_id=retry["task_id"], attempt_id=retry["attempt_id"], iterations=good_vals, compute_ms=1.0))
        assert good_ws.receive_json()["payload"]["status"] == "committed"
        snap = session.get(f"/api/v1/jobs/{job['job_id']}").json()
        assert snap["job"]["status"] == "completed"

    # Diagnostics export must redact host/join tokens
    diag = session.get("/api/v1/diagnostics").json()
    assert probe.HOST_TOKEN not in json.dumps(diag)
    assert probe.JOIN_TOKEN not in json.dumps(diag)


def test_python_sdk_and_cli_against_live_uvicorn(monkeypatch, tmp_path):
    import socket
    import threading
    import time
    import uvicorn

    monkeypatch.setattr(probe, "engine", EngineService(store=JobStore(tmp_path / "sdk.sqlite3")))
    monkeypatch.setattr(probe, "JOB_ID", None)
    monkeypatch.setattr(probe, "active_connections", set())
    monkeypatch.setattr(probe, "worker_sockets", {})
    monkeypatch.setattr(probe, "worker_kernels", {})
    monkeypatch.setattr(probe, "report", probe.LanReport())
    monkeypatch.setattr(probe, "resources", ResourceManager())

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(uvicorn.Config(probe.app, log_level="error", ws="websockets-sansio"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            time.sleep(0.01)
        assert server.started

        from websockets.sync.client import connect
        ws_url = f"ws://127.0.0.1:{port}/ws/worker"
        with connect(ws_url, origin=origin, proxy=None) as ws:
            ws.send(json.dumps(probe.message("worker.hello", join_token=probe.JOIN_TOKEN, slots=1, kernels=[MONTE_CARLO])))
            wid = json.loads(ws.recv(timeout=4))["payload"]["worker_id"]

            client = SwarmClient(probe.HOST_TOKEN, origin)
            assert client.resources()["connected_workers"] == 1
            job = client.submit(MONTE_CARLO, size=64, iterations=64, scheduling="single")

            ws.send(json.dumps(probe.message("worker.ready", worker_id=wid, free_slots=1)))
            task = json.loads(ws.recv(timeout=4))["payload"]
            vals = reference_monte_carlo_tile(task["input"])
            ws.send(json.dumps(probe.message("task.result", job_id=task["job_id"], task_id=task["task_id"], attempt_id=task["attempt_id"], iterations=vals, compute_ms=1.0)))
            assert json.loads(ws.recv(timeout=4))["payload"]["status"] == "committed"

            done = job.wait(timeout=10)
            assert done["job"]["status"] == "completed"
            assert done["report"]["matches_reference"] is True
            assert len(job.result()) == 64 * 64 * 2

            # Verify CLI invocation against live server
            out = subprocess.check_output(
                [sys.executable, "-m", "packages.swarm_cli", "--origin", origin, "--token", probe.HOST_TOKEN, "health"],
                cwd=ROOT,
                text=True,
                timeout=10,
            )
            assert json.loads(out)["status"] == "ok"
    finally:
        server.should_exit = True
        thread.join(5)
        sock.close()


@contextmanager
def _restartable_coordinator(database, startup_log):
    launcher = """
import socket
import uvicorn
from apps.coordinator.server import app
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    print("Test port:", listener.getsockname()[1], flush=True)
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="websockets-sansio"))
    server.run(sockets=[listener])
"""
    with startup_log.open("w", encoding="utf-8") as output:
        process = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-u", "-c", launcher],
            cwd=ROOT, env=dict(os.environ, SWARM_DB=str(database)),
            stdout=output, stderr=subprocess.STDOUT,
        )
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and process.poll() is None:
            lines = dict(line.split(": ", 1) for line in startup_log.read_text(encoding="utf-8").splitlines() if ": " in line)
            if all(key in lines for key in ("Test port", "Host control token", "Join code")):
                port = int(lines["Test port"])
                origin = f"http://127.0.0.1:{port}"
                http = HTTPConnection("127.0.0.1", port, timeout=1)
                try:
                    http.request("GET", "/readyz")
                    if http.getresponse().status == 200:
                        break
                except OSError:
                    pass
                finally:
                    http.close()
            time.sleep(0.05)
        else:
            pytest.fail("Test coordinator did not become ready")
        yield process, origin, lines["Host control token"], lines["Join code"]
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)


@contextmanager
def _connect_worker(origin, join_code):
    with connect(origin.replace("http:", "ws:", 1) + "/ws/worker", origin=origin, proxy=None) as worker:
        worker.send(json.dumps(probe.message(
            "worker.hello", join_token=join_code, slots=1, kernels=[MONTE_CARLO], backend="cpu",
        )))
        yield worker, json.loads(worker.recv(timeout=5))["payload"]["worker_id"]


def _claim_tile(worker, worker_id):
    worker.send(json.dumps(probe.message("worker.ready", worker_id=worker_id, free_slots=1)))
    message = json.loads(worker.recv(timeout=5))
    assert message["type"] == "task.assign"
    return message["payload"]


def _commit_reference_tile(worker, task):
    worker.send(json.dumps(probe.message(
        "task.result", **{key: task[key] for key in probe.TASK_IDS},
        iterations=reference_monte_carlo_tile(task["input"]), backend="cpu", compute_ms=1.0,
    )))
    assert json.loads(worker.recv(timeout=5))["payload"]["status"] == "committed"


def test_live_restart_recovers_active_job_and_priority_queue(tmp_path):
    database = tmp_path / "restart.sqlite3"
    log = tmp_path / "startup.log"
    with _restartable_coordinator(database, log) as (process, origin, token, join_code):
        with _connect_worker(origin, join_code) as (worker, worker_id):
            client = SwarmClient(token, origin)
            a = client.submit(MONTE_CARLO, size=128, iterations=16, scheduling="single",
                              backend="cpu", verify="spot_check")
            _commit_reference_tile(worker, _claim_tile(worker, worker_id))
            assigned = _claim_tile(worker, worker_id)
            b = client.submit(MONTE_CARLO, size=64, iterations=64, scheduling="single", priority=20)
            c = client.submit(MONTE_CARLO, size=64, iterations=64, scheduling="single",
                              priority=80, verify="spot_check")
            assert a.status()["job"]["spot_checked_tiles"] == 1
            process.kill()
            process.wait(timeout=5)

    with _restartable_coordinator(database, log) as (_, origin, token, join_code):
        client = SwarmClient(token, origin)
        progress = client.status(a.job_id)
        assert progress["job"]["recovered"]
        assert progress["job"]["status"] == "running"
        assert progress["job"]["backend_policy"] == "cpu"
        assert progress["job"]["committed_tasks"] == 1
        assert progress["report"]["restored_pixels"] == 4096
        assert progress["report"]["spot_checked_tiles"] == 1
        assert client.status(c.job_id)["job"]["queue_position"] == 1
        assert client.status(b.job_id)["job"]["queue_position"] == 2

        with _connect_worker(origin, join_code) as (worker, worker_id):
            first = _claim_tile(worker, worker_id)
            assert first["task_id"] == assigned["task_id"]
            assert first["attempt_id"] != assigned["attempt_id"]
            assert first["backend"] == "cpu"
            _commit_reference_tile(worker, first)
            for _ in range(2):
                task = _claim_tile(worker, worker_id)
                assert task["job_id"] == a.job_id
                _commit_reference_tile(worker, task)

        # The first result from a fresh worker deterministically exercises
        # the verification policy restored for the queued job.
        with _connect_worker(origin, join_code) as (worker, worker_id):
            for job_id in (c.job_id, b.job_id):
                task = _claim_tile(worker, worker_id)
                assert task["job_id"] == job_id
                _commit_reference_tile(worker, task)

        assert client.status(a.job_id)["report"]["spot_checked_tiles"] >= 2
        assert client.status(c.job_id)["report"]["spot_checked_tiles"] == 1
        assert client.status(b.job_id)["report"]["spot_checked_tiles"] == 0
        for job, size, samples in ((a, 128, 16), (b, 64, 64), (c, 64, 64)):
            values = reference_monte_carlo_tile({
                "image_width": size, "width": size, "height": size, "x": 0, "y": 0,
                "max_iterations": samples,
            })
            assert client.status(job.job_id)["job"]["status"] == "completed"
            assert client.result(job.job_id) == struct.pack(f"<{len(values)}H", *values)
