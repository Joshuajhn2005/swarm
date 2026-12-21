"""Focused regression tests for Batch 1 & Batch 2 commercial hardening fixes."""

import base64
from datetime import datetime, timedelta, timezone
import json

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from apps.coordinator.engine.job_store import JobStore
from apps.coordinator.engine.resources import ResourceManager
from apps.coordinator.engine.security import TokenManager, parse_iso_utc
from apps.coordinator.engine.service import CONVOLUTION, EngineService, KERNEL, MONTE_CARLO
from benchmarks import lan_probe as probe

HEADERS = {"origin": "http://testserver"}


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    store = JobStore(tmp_path / "hardening.sqlite3")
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
        yield host, store


def test_convolution_restart_restores_input_and_spot_check_failures(tmp_path):
    store = JobStore(tmp_path / "conv.sqlite3")
    engine = EngineService(store=store, clock=lambda: 10.0)
    engine.on_worker_join("w1", [CONVOLUTION], 1)
    pixels = bytes([10, 20, 30, 40])
    created = engine.create_job(
        {
            "kernel": CONVOLUTION,
            "image_width": 2,
            "image_height": 2,
            "channels": 1,
            "preset": "box_blur_3x3",
            "pixels_b64": base64.b64encode(pixels).decode("ascii"),
        },
        verification_mode="spot_check",
    )
    jid = created["job_id"]
    task = engine.on_worker_ready("w1", 1, 10.0)["payload"]
    bad = engine.on_worker_result(
        "w1",
        {
            "job_id": jid,
            "task_id": task["task_id"],
            "attempt_id": task["attempt_id"],
            "iterations": [0, 0, 0, 0],
            "compute_ms": 1.0,
        },
        10.5,
        spot_check=True,
    )
    assert bad["payload"]["status"] == "rejected"

    # Restart from SQLite — must not crash with NameError and must retain verification_failed.
    restarted = EngineService(store=store, clock=lambda: 20.0)
    restored_list = restarted.restore_all()
    assert len(restored_list) == 1
    restored = restored_list[0]
    assert restored["job_id"] == jid
    assert restored["kernel"] == CONVOLUTION
    assert restored["spot_check_failures"] == 1
    assert restored["verification_status"] == "verification_failed"
    assert restarted._jobs[jid].extra_input["pixels_b64"] == base64.b64encode(pixels).decode("ascii")


def test_convolution_oversized_b64_rejected_before_decode():
    engine = EngineService()
    with pytest.raises(ValueError, match="length does not match"):
        engine.create_job(
            {
                "kernel": CONVOLUTION,
                "image_width": 1,
                "image_height": 1,
                "channels": 1,
                "preset": "box_blur_3x3",
                "pixels_b64": "A" * 1024,
            }
        )


def test_on_worker_leave_skips_terminal_job_and_retries_active_job():
    now = 0.0
    engine = EngineService(clock=lambda: now)
    engine.on_worker_join("w1", [KERNEL], 2)
    j1 = engine.create_job({"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16})
    a1 = engine.on_worker_ready("w1", 1, 0.0)["payload"]
    engine.cancel_job(j1["job_id"])

    # Put a stale terminal assignment in front of a live running assignment on w1.
    j2 = engine.create_job({"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16})
    a2 = engine.on_worker_ready("w1", 1, 1.0)["payload"]
    from apps.coordinator.engine.service import Assignment
    engine._workers["w1"].assignments = {
        a1["task_id"]: Assignment(j1["job_id"], a1["task_id"], a1["attempt_id"], "w1", 0.0, 30.0),
        a2["task_id"]: engine._workers["w1"].assignments[a2["task_id"]],
    }
    engine.on_worker_leave("w1", 2.0)
    assert a2["task_id"] in engine._jobs[j2["job_id"]].pending


def test_gpu_worker_not_permanently_downgraded_on_cpu_commit():
    rm = ResourceManager()
    rm.register_worker(
        worker_id="gpu-1",
        participant_id="p1",
        peer="host",
        kernels=[MONTE_CARLO, CONVOLUTION],
        preferred_backend="webgpu",
    )
    rm.record_commit(
        worker_id="gpu-1", kernel=MONTE_CARLO, backend="cpu",
        tile_count=1, pixels=4096, duration_s=0.01, compute_ms=5.0,
    )
    assert rm.workers["gpu-1"].gpu_fallback_observed is False
    rm.record_commit(
        worker_id="gpu-1", kernel=MONTE_CARLO, backend="cpu",
        tile_count=1, pixels=4096, duration_s=0.01, compute_ms=5.0,
        gpu_fallback=True,
    )
    assert rm.workers["gpu-1"].gpu_fallback_observed is True


def test_tenant_isolation_long_token_name_and_expiry(isolated):
    host, store = isolated
    long_name = "t" * 75  # Previously failed len(owner) <= 64!
    tok_a = host.post("/api/v1/tokens", json={"name": long_name})
    tok_b = host.post("/api/v1/tokens", json={"name": long_name})
    assert tok_a.status_code == 201 and tok_b.status_code == 201
    assert tok_a.headers["cache-control"] == "no-store"
    assert tok_a.headers["x-content-type-options"] == "nosniff"
    key_a = tok_a.json()["token"]
    key_b = tok_b.json()["token"]
    id_a = tok_a.json()["token_id"]

    # Reject bad expires_at cleanly.
    bad_exp = host.post("/api/v1/tokens", json={"name": "bad", "expires_at": "not-a-date"})
    assert bad_exp.status_code == 400

    # Expired token with trailing 'Z' is rejected using UTC parsing.
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    tok_exp = host.post("/api/v1/tokens", json={"name": "expired", "expires_at": past})
    assert tok_exp.status_code == 201
    assert host.get("/api/v1/jobs", headers={"x-host-token": "", "x-api-key": tok_exp.json()["token"]}).status_code == 403

    with host.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        ws.send_json({"v": 1, "type": "worker.hello", "payload": {
            "join_token": probe.JOIN_TOKEN, "slots": 1, "kernels": [KERNEL]
        }})
        assert ws.receive_json()["type"] == "worker.accepted"

        sub_a = host.post(
            "/api/v1/jobs",
            headers={"x-host-token": "", "x-api-key": key_a},
            json={"kernel": KERNEL, "size": 64, "iterations": 16},
        )
        assert sub_a.status_code == 201
        job_a = sub_a.json()
        assert job_a["owner"] == f"tok:{id_a}"
        jid_a = job_a["job_id"]

        # Token B cannot see, read, pause, resume, cancel, stream, or download Token A's job.
        hdr_b = {"x-host-token": "", "x-api-key": key_b}
        assert host.get("/api/v1/jobs", headers=hdr_b).json()["jobs"] == []
        assert host.get(f"/api/v1/jobs/{jid_a}", headers=hdr_b).status_code == 404
        assert host.post(f"/api/v1/jobs/{jid_a}/pause", headers=hdr_b).status_code == 404
        assert host.post(f"/api/v1/jobs/{jid_a}/resume", headers=hdr_b).status_code == 404
        assert host.post(f"/api/v1/jobs/{jid_a}/cancel", headers=hdr_b).status_code == 404
        assert host.get(f"/api/v1/jobs/{jid_a}/result", headers=hdr_b).status_code == 404
        assert host.get(f"/api/v1/jobs/{jid_a}/events", headers=hdr_b).status_code == 404

        # Token A reading active JOB_ID does not receive host worker list.
        hdr_a = {"x-host-token": "", "x-api-key": key_a}
        view_a = host.get(f"/api/v1/jobs/{jid_a}", headers=hdr_a)
        assert view_a.status_code == 200
        assert view_a.json()["workers"] == []
        assert "remote_available" not in view_a.json()

        # Host still sees full job and workers.
        assert host.get(f"/api/v1/jobs/{jid_a}").json()["workers"]


def test_sqlite_result_preserves_verification_status_and_prune_uses_utc(isolated):
    host, store = isolated
    store.create(
        type("J", (), dict(
            job_id="j-saved", kernel=KERNEL, width=64, height=64, max_iterations=16,
            created_at=datetime.now(timezone.utc).isoformat(), status="completed",
            backend_policy="cpu", priority=50, owner="host", deadline_ms=None,
            extra_input=None, verification_status="reference_matched",
            verification_mode="none", activated_at=None, deadline_at=None,
        ))(),
        "single",
    )
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    store.save_result(
        job_id="j-saved", content_type="application/octet-stream", encoding="uint16-le",
        width=64, height=64, channels=1, sha256="0" * 64, data=b"\x00" * 16,
        expires_at=future, verification_status="reference_matched",
    )
    res = host.get("/api/v1/jobs/j-saved/result")
    assert res.status_code == 200
    assert res.headers["x-verification-status"] == "reference_matched"
    assert store.prune_expired_results() == 0

    store.save_result(
        job_id="j-saved", content_type="application/octet-stream", encoding="uint16-le",
        width=64, height=64, channels=1, sha256="0" * 64, data=b"\x00" * 16,
        expires_at=past, verification_status="reference_matched",
    )
    assert store.prune_expired_results() == 1
    assert parse_iso_utc(past) < parse_iso_utc(future)


def test_malformed_ws_frames_close_cleanly_with_1008(isolated):
    host, _ = isolated
    # Binary first frame
    with host.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        ws.send_bytes(b"\x01\x02\x03")
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
        assert exc.value.code == 1008

    for bad_text in ("null", "123", "[123]", '{"v":1,"type":"worker.heartbeat","payload":{"x":NaN}}'):
        with host.websocket_connect("/ws/worker", headers=HEADERS) as ws:
            ws.send_json({"v": 1, "type": "worker.hello", "payload": {
                "join_token": probe.JOIN_TOKEN, "slots": 1, "kernels": [KERNEL]
            }})
            assert ws.receive_json()["type"] == "worker.accepted"
            ws.send_text(bad_text)
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_text()
            assert exc.value.code == 1008


def test_participant_quarantine_blocks_reconnect(isolated):
    host, _ = isolated
    nonce = "abc123def456abc123def45601234567"
    with host.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        ws.send_json({"v": 1, "type": "worker.hello", "payload": {
            "join_token": probe.JOIN_TOKEN, "slots": 1, "kernels": [KERNEL], "participant_nonce": nonce,
        }})
        wid = ws.receive_json()["payload"]["worker_id"]
        probe.resources.record_spot_check(wid, False, "spot-check mismatch")

    with host.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        ws.send_json({"v": 1, "type": "worker.hello", "payload": {
            "join_token": probe.JOIN_TOKEN, "slots": 1, "kernels": [KERNEL], "participant_nonce": nonce,
        }})
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
        assert exc.value.code == 1008
        assert exc.value.reason == "verification-failed"


def test_security_headers_fast_health_and_list_jobs_positions(isolated):
    host, _ = isolated
    page = host.get("/")
    assert page.status_code == 200
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["referrer-policy"] == "no-referrer"
    assert page.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert host.get("/healthz").status_code == 200
    assert host.get("/readyz").status_code == 200

    engine = probe.engine
    engine.create_job({"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16}, priority=50)
    j_low = engine.create_job({"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16}, allow_queue=True, priority=10)
    j_hi = engine.create_job({"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16}, allow_queue=True, priority=90)
    j_mid = engine.create_job({"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16}, allow_queue=True, priority=50)
    by_id = {j["job_id"]: j for j in engine.list_jobs()}
    assert by_id[j_hi["job_id"]]["queue_position"] == 0
    assert by_id[j_mid["job_id"]]["queue_position"] == 1
    assert by_id[j_low["job_id"]]["queue_position"] == 2
