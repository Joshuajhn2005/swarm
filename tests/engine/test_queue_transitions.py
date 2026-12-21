"""Focused regression tests for queue transitions, deadlines, and worker-loss grace."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from threading import Event
import time

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect
from websockets.sync.client import connect

from apps.coordinator.engine.job_store import JobStore
from apps.coordinator.engine.observability import EventRingBuffer
from apps.coordinator.engine.protocol import DTYPE_UINT8, encode_result_frame
from apps.coordinator.engine.resources import ResourceManager
from apps.coordinator.engine import service as engine_service
from apps.coordinator.engine.service import EngineService, KERNEL, MONTE_CARLO
from apps.coordinator.engine.verification import reference_mandelbrot_tile, reference_monte_carlo_tile
from benchmarks import lan_probe as probe
from swarm import SwarmClient

ROOT = Path(__file__).resolve().parents[2]
HEADERS = {"origin": "http://testserver"}


class _FakeClock:
    def __init__(self, mono=0.0, wall=None):
        self.mono = mono
        self.wall = wall or datetime(2026, 12, 20, 4, 0, 0, tzinfo=timezone.utc)

    def monotonic(self):
        return self.mono

    def utcnow(self):
        return self.wall

    def advance(self, seconds):
        self.mono += seconds
        self.wall += timedelta(seconds=seconds)


@pytest.fixture
def isolated_probe(monkeypatch, tmp_path):
    store = JobStore(tmp_path / "queue.sqlite3")
    events = EventRingBuffer()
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
    monkeypatch.setattr(probe, "event_log", events)
    monkeypatch.setattr(probe, "benchmark_started_at", None)
    monkeypatch.setattr(probe, "benchmark_elapsed", None)
    monkeypatch.setattr(probe, "_grace_job_id", None)
    monkeypatch.setattr(probe, "_grace_started_mono", None)
    monkeypatch.setattr(probe, "MAINTENANCE_INTERVAL_SECONDS", 0.02)
    monkeypatch.setattr(probe, "WORKER_LOSS_GRACE_SECONDS", 60.0)
    with TestClient(probe.app, client=("127.0.0.1", 50000)) as host:
        host.headers["x-host-token"] = probe.HOST_TOKEN
        yield host, store, events
    assert probe._maintenance_task is None


def _join(ws, kernels=None, backend="cpu"):
    ws.send_json(probe.message(
        "worker.hello",
        join_token=probe.JOIN_TOKEN,
        slots=1,
        kernels=kernels or [KERNEL, MONTE_CARLO],
        backend=backend,
    ))
    accepted = ws.receive_json()
    assert accepted["type"] == "worker.accepted"
    return accepted["payload"]["worker_id"]


def _ready(ws, worker_id):
    ws.send_json(probe.message("worker.ready", worker_id=worker_id, free_slots=1))
    return ws.receive_json()


def _commit_tile(ws, task, kernel=MONTE_CARLO, backend="cpu"):
    values = (
        reference_monte_carlo_tile(task["input"])
        if kernel == MONTE_CARLO
        else reference_mandelbrot_tile(task["input"])
    )
    ws.send_json(probe.message(
        "task.result",
        **{key: task[key] for key in probe.TASK_IDS},
        iterations=values,
        compute_ms=1.0,
        backend=backend,
    ))
    return ws.receive_json(), values


def _wait_until(predicate, timeout=5.0, interval=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError("Timed out waiting for expected state transition")


def test_deadline_persists_across_restart_excludes_queue_wait_and_runs_during_pause(tmp_path):
    store = JobStore(tmp_path / "deadline.sqlite3")
    clock = _FakeClock()
    engine = EngineService(clock=clock.monotonic, wall_clock=clock.utcnow, store=store, lease_ms=30000)

    a = engine.create_job(
        {"kernel": MONTE_CARLO, "image_width": 64, "image_height": 64, "max_iterations": 16},
        allow_queue=True, deadline_ms=10000,
    )
    b = engine.create_job(
        {"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16},
        allow_queue=True, deadline_ms=5000,
    )
    assert a["activated_at"] is not None and a["deadline_at"] is not None
    assert b["activated_at"] is None and b["deadline_at"] is None

    # Pause does not suspend A's explicit deadline.
    engine.set_paused(a["job_id"], True)
    clock.advance(7.0)

    # Simulate restart with 3.0s remaining on A; B still has not been activated.
    resumed = EngineService(clock=clock.monotonic, wall_clock=clock.utcnow, store=store, lease_ms=30000)
    resumed.restore_all()
    assert resumed.active_job_id() == a["job_id"]
    assert resumed.get_job(a["job_id"])["deadline_at"] == a["deadline_at"]
    assert resumed.get_job(b["job_id"])["activated_at"] is None
    assert resumed.get_job(b["job_id"])["deadline_at"] is None

    clock.advance(2.9)
    resumed.tick(clock.monotonic())
    assert resumed.active_job_id() == a["job_id"]

    clock.advance(0.1)
    resumed.tick(clock.monotonic())
    assert resumed.get_job(a["job_id"])["status"] == "failed"
    assert resumed.get_job(a["job_id"])["error"] == "job deadline exceeded"
    # B gets its full 5s budget starting when promoted (queue wait excluded).
    assert resumed.active_job_id() == b["job_id"]
    assert resumed.get_job(b["job_id"])["activated_at"] == clock.utcnow().isoformat()
    clock.advance(4.9)
    resumed.tick(clock.monotonic())
    assert resumed.active_job_id() == b["job_id"]
    clock.advance(0.1)
    resumed.tick(clock.monotonic())
    assert resumed.get_job(b["job_id"])["status"] == "failed"
    assert resumed.get_job(b["job_id"])["error"] == "job deadline exceeded"


def test_legacy_database_without_activation_columns_migrates_deadlines(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    store = JobStore(path)
    clock = _FakeClock()
    engine = EngineService(clock=clock.monotonic, wall_clock=clock.utcnow, store=store)
    a = engine.create_job(
        {"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16},
        allow_queue=True, deadline_ms=5000,
    )
    engine.on_worker_join("w", [KERNEL], 1)
    engine.claim_batch("w", 1, clock.monotonic())
    b = engine.create_job(
        {"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16},
        allow_queue=True, deadline_ms=5000,
    )
    with store.connect() as db:
        db.execute("ALTER TABLE jobs DROP COLUMN activated_at")
        db.execute("ALTER TABLE jobs DROP COLUMN deadline_at")

    clock.advance(6.0)
    migrated_store = JobStore(path)
    recovered = EngineService(clock=clock.monotonic, wall_clock=clock.utcnow, store=migrated_store)
    recovered.restore_all()
    # Active legacy job falls back to created_at + deadline_ms and expires immediately;
    # queued legacy job starts fresh with its full 5s deadline.
    assert recovered.get_job(a["job_id"])["status"] == "failed"
    assert recovered.get_job(a["job_id"])["error"] == "job deadline exceeded"
    assert recovered.active_job_id() == b["job_id"]
    assert recovered.get_job(b["job_id"])["activated_at"] == clock.utcnow().isoformat()
    clock.advance(4.9)
    recovered.tick(clock.monotonic())
    assert recovered.active_job_id() == b["job_id"]


def test_active_job_expires_without_worker_traffic_and_promotes_next(isolated_probe):
    host, _, events = isolated_probe
    # Start A with a 1s deadline and enqueue B behind it; then disconnect all workers
    # so zero heartbeats or worker frames arrive before A expires.
    with host.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        wid = _join(ws)
        a = host.post("/api/v1/jobs", json={
            "kernel": MONTE_CARLO, "size": 64, "iterations": 64,
            "scheduling": "single", "deadline_ms": 1000,
        }).json()
        b = host.post("/api/v1/jobs", json={
            "kernel": MONTE_CARLO, "size": 64, "iterations": 64,
            "scheduling": "single", "priority": 80,
        }).json()
        assert a["queue_position"] == 0
        assert b["queue_position"] == 1
        assert _ready(ws, wid)["payload"]["job_id"] == a["job_id"]

    # No workers connected, no heartbeats, no HTTP polling needed for expiry.
    _wait_until(lambda: probe.JOB_ID == b["job_id"], timeout=4.0)
    assert probe.engine.get_job(a["job_id"])["status"] == "failed"
    assert probe.engine.get_job(a["job_id"])["error"] == "job deadline exceeded"
    assert probe.engine.active_job_id() == b["job_id"]
    assert host.get(f"/api/v1/jobs/{a['job_id']}").json()["job"]["status"] == "failed"
    assert host.get(f"/api/v1/jobs/{b['job_id']}").json()["job"]["queue_position"] == 0
    assert host.get(f"/api/v1/jobs/{a['job_id']}/result").status_code == 409
    assert len(events.recent(event_type="job.failed", job_id=a["job_id"])) == 1

    # Reconnect and complete B; downloaded bytes match the independent reference.
    with host.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        wid = _join(ws)
        task = _ready(ws, wid)["payload"]
        assert task["job_id"] == b["job_id"]
        ack, expected = _commit_tile(ws, task, kernel=MONTE_CARLO)
        assert ack["payload"]["status"] == "committed"

    assert host.get(f"/api/v1/jobs/{b['job_id']}").json()["job"]["status"] == "completed"
    assert host.get(f"/api/v1/jobs/{b['job_id']}/result").content == struct.pack(f"<{len(expected)}H", *expected)


def test_retry_exhaustion_syncs_coordinator_and_promotes_next(isolated_probe, monkeypatch):
    host, store, events = isolated_probe
    # Replace engine with max_attempts=2 for deterministic fast exhaustion.
    monkeypatch.setattr(probe, "engine", EngineService(store=store, lease_ms=30000, max_attempts=2))
    with host.websocket_connect("/ws/worker", headers=HEADERS) as w1, \
            host.websocket_connect("/ws/worker", headers=HEADERS) as w2:
        id1 = _join(w1)
        id2 = _join(w2)
        a = host.post("/api/v1/jobs", json={
            "kernel": MONTE_CARLO, "size": 64, "iterations": 64, "scheduling": "single",
        }).json()
        b = host.post("/api/v1/jobs", json={
            "kernel": KERNEL, "size": 64, "iterations": 16, "scheduling": "single",
        }).json()

        t1 = _ready(w1, id1)["payload"]
        w1.send_json(probe.message("task.failed", **{k: t1[k] for k in probe.TASK_IDS}, code="compute_error"))
        assert w1.receive_json()["payload"]["status"] == "rejected"
        with pytest.raises(WebSocketDisconnect):
            w1.receive_json()

        # Second failure exhausts max_attempts=2 and must promote B immediately in coordinator state.
        t2 = _ready(w2, id2)["payload"]
        assert t2["job_id"] == a["job_id"]
        w2.send_json(probe.message("task.failed", **{k: t2[k] for k in probe.TASK_IDS}, code="compute_error"))
        assert w2.receive_json()["payload"]["status"] == "rejected"
        with pytest.raises(WebSocketDisconnect):
            w2.receive_json()

    assert probe.engine.get_job(a["job_id"])["status"] == "failed"
    assert probe.engine.get_job(a["job_id"])["error"] == "task retry budget exhausted"
    assert probe.JOB_ID == b["job_id"]
    assert probe.engine.active_job_id() == b["job_id"]
    assert probe.report.kernel == KERNEL
    assert host.get(f"/api/v1/jobs/{a['job_id']}").json()["job"]["status"] == "failed"
    assert host.get(f"/api/v1/jobs/{b['job_id']}").json()["job"]["queue_position"] == 0
    assert len(events.recent(event_type="job.failed", job_id=a["job_id"])) == 1

    with host.websocket_connect("/ws/worker", headers=HEADERS) as w3:
        id3 = _join(w3)
        tb = _ready(w3, id3)["payload"]
        assert tb["job_id"] == b["job_id"]
        ack, expected = _commit_tile(w3, tb, kernel=KERNEL)
        assert ack["payload"]["status"] == "committed"
    assert host.get(f"/api/v1/jobs/{b['job_id']}/result").content == struct.pack(f"<{len(expected)}H", *expected)


def test_lease_expiry_retries_exhaust_via_maintenance_loop(isolated_probe, monkeypatch):
    host, store, events = isolated_probe
    monkeypatch.setattr(probe, "engine", EngineService(store=store, lease_ms=150, max_attempts=1))
    with host.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        wid = _join(ws)
        a = host.post("/api/v1/jobs", json={
            "kernel": MONTE_CARLO, "size": 64, "iterations": 16, "scheduling": "single",
        }).json()
        b = host.post("/api/v1/jobs", json={
            "kernel": KERNEL, "size": 64, "iterations": 16, "scheduling": "single",
        }).json()
        assert _ready(ws, wid)["payload"]["job_id"] == a["job_id"]
        # Send no heartbeat or result; maintenance task must expire the lease and promote B.
        _wait_until(lambda: probe.JOB_ID == b["job_id"], timeout=3.0)
        assert probe.engine.get_job(a["job_id"])["status"] == "failed"
        assert probe.engine.get_job(a["job_id"])["error"] == "task retry budget exhausted"
        assert probe.report.kernel == KERNEL
        assert len(events.recent(event_type="job.failed", job_id=a["job_id"])) == 1


def test_webgpu_job_grace_expiry_promotes_cpu_job_and_preserves_409_on_submit(isolated_probe, monkeypatch):
    host, _, events = isolated_probe
    monkeypatch.setattr(probe, "WORKER_LOSS_GRACE_SECONDS", 0.35)

    # Empty pool submission still returns HTTP 409.
    assert host.post("/api/v1/jobs", json={"kernel": MONTE_CARLO, "size": 64, "iterations": 16}).status_code == 409

    with host.websocket_connect("/ws/worker", headers=HEADERS) as cpu_ws:
        cpu_id = _join(cpu_ws, backend="cpu")
        with host.websocket_connect("/ws/worker", headers=HEADERS) as gpu_ws:
            gpu_id = _join(gpu_ws, backend="webgpu")
            a = host.post("/api/v1/jobs", json={
                "kernel": MONTE_CARLO, "size": 64, "iterations": 16,
                "scheduling": "single", "backend_policy": "webgpu",
            }).json()
            b = host.post("/api/v1/jobs", json={
                "kernel": KERNEL, "size": 64, "iterations": 16,
                "scheduling": "single", "backend_policy": "cpu",
            }).json()
            assert _ready(gpu_ws, gpu_id)["payload"]["job_id"] == a["job_id"]
            # WebGPU worker disconnects; CPU-only worker stays connected.

        # During grace period, A stays active and CPU worker stays idle.
        status = host.get("/benchmark/status").json()
        assert status["job"]["job_id"] == a["job_id"]
        assert status["worker_loss_grace_seconds"] is not None
        assert _ready(cpu_ws, cpu_id)["type"] == "worker.idle"

        # Pause cancels grace timer; resume starts a fresh full grace period.
        assert host.post(f"/api/v1/jobs/{a['job_id']}/pause").json()["paused"] is True
        assert host.get("/benchmark/status").json()["worker_loss_grace_seconds"] is None
        time.sleep(0.45)
        assert probe.engine.get_job(a["job_id"])["status"] == "running"
        assert host.post(f"/api/v1/jobs/{a['job_id']}/resume").json()["paused"] is False
        assert host.get("/benchmark/status").json()["worker_loss_grace_seconds"] is not None

        # After the fresh grace expires, A fails and CPU-compatible B is promoted.
        _wait_until(lambda: probe.JOB_ID == b["job_id"], timeout=3.0)
        assert probe.engine.get_job(a["job_id"])["status"] == "failed"
        assert "WebGPU" in probe.engine.get_job(a["job_id"])["error"]
        assert probe.engine.active_job_id() == b["job_id"]
        assert len(events.recent(event_type="job.failed", job_id=a["job_id"])) == 1

        task = _ready(cpu_ws, cpu_id)["payload"]
        assert task["job_id"] == b["job_id"]
        assert task["backend"] == "cpu"
        ack, expected = _commit_tile(cpu_ws, task, kernel=KERNEL, backend="cpu")
        assert ack["payload"]["status"] == "committed"

    assert host.get(f"/api/v1/jobs/{b['job_id']}").json()["job"]["status"] == "completed"
    assert host.get(f"/api/v1/jobs/{b['job_id']}/result").content == struct.pack(f"<{len(expected)}H", *expected)


def test_compatible_worker_reconnect_within_grace_resumes_with_new_attempt(isolated_probe, monkeypatch):
    host, _, events = isolated_probe
    monkeypatch.setattr(probe, "WORKER_LOSS_GRACE_SECONDS", 5.0)

    with host.websocket_connect("/ws/worker", headers=HEADERS) as cpu_ws:
        _join(cpu_ws, backend="cpu")
        with host.websocket_connect("/ws/worker", headers=HEADERS) as gpu_ws:
            gpu_id = _join(gpu_ws, backend="webgpu")
            a = host.post("/api/v1/jobs", json={
                "kernel": MONTE_CARLO, "size": 128, "iterations": 16,
                "scheduling": "single", "backend_policy": "webgpu",
            }).json()
            first = _ready(gpu_ws, gpu_id)["payload"]
            ack, _ = _commit_tile(gpu_ws, first, kernel=MONTE_CARLO, backend="webgpu")
            assert ack["payload"]["status"] == "committed"
            lost = _ready(gpu_ws, gpu_id)["payload"]

        assert host.get("/benchmark/status").json()["worker_loss_grace_seconds"] is not None
        assert host.get(f"/api/v1/jobs/{a['job_id']}").json()["job"]["committed_tasks"] == 1

        with host.websocket_connect("/ws/worker", headers=HEADERS) as gpu_ws2:
            gpu_id2 = _join(gpu_ws2, backend="webgpu")
            assert host.get("/benchmark/status").json()["worker_loss_grace_seconds"] is None
            assert events.recent(event_type="job.workers_recovered", job_id=a["job_id"])
            attempts = {}
            for _ in range(3):
                task = _ready(gpu_ws2, gpu_id2)["payload"]
                assert task["job_id"] == a["job_id"]
                attempts[task["task_id"]] = task["attempt_id"]
                ack, _ = _commit_tile(gpu_ws2, task, kernel=MONTE_CARLO, backend="webgpu")
                assert ack["payload"]["status"] == "committed"
            assert lost["task_id"] in attempts
            assert attempts[lost["task_id"]] != lost["attempt_id"]

    expected = reference_monte_carlo_tile({
        "image_width": 128, "width": 128, "height": 128, "x": 0, "y": 0, "max_iterations": 16,
    })
    assert host.get(f"/api/v1/jobs/{a['job_id']}").json()["job"]["status"] == "completed"
    assert host.get(f"/api/v1/jobs/{a['job_id']}/result").content == struct.pack(f"<{len(expected)}H", *expected)


def test_job_that_loses_compatible_workers_while_queued_gets_grace_on_promotion(isolated_probe, monkeypatch):
    host, _, events = isolated_probe
    monkeypatch.setattr(probe, "WORKER_LOSS_GRACE_SECONDS", 0.35)
    cpu_job = {"kernel": KERNEL, "size": 64, "iterations": 16, "scheduling": "single"}
    with host.websocket_connect("/ws/worker", headers=HEADERS) as cpu_ws:
        cpu_id = _join(cpu_ws, backend="cpu")
        a = host.post("/api/v1/jobs", json=cpu_job).json()
        assignment = _ready(cpu_ws, cpu_id)["payload"]
        assert assignment["job_id"] == a["job_id"]

        with host.websocket_connect("/ws/worker", headers=HEADERS) as gpu_ws:
            _join(gpu_ws, backend="webgpu")
            b = host.post("/api/v1/jobs", json={
                **cpu_job, "kernel": MONTE_CARLO, "backend_policy": "webgpu", "priority": 80,
            }).json()
            c = host.post("/api/v1/jobs", json={**cpu_job, "priority": 20}).json()
        assert host.get(f"/api/v1/jobs/{b['job_id']}").json()["job"]["queue_position"] == 1
        assert not events.recent(event_type="job.waiting_for_workers", job_id=b["job_id"])

        ack, _ = _commit_tile(cpu_ws, assignment, kernel=KERNEL)
        assert ack["payload"]["status"] == "committed"
        _wait_until(lambda: probe.JOB_ID == c["job_id"], timeout=3.0)
        assert len(events.recent(event_type="job.waiting_for_workers", job_id=b["job_id"])) == 1
        assert host.get(f"/api/v1/jobs/{b['job_id']}").json()["job"]["status"] == "failed"
        task = _ready(cpu_ws, cpu_id)["payload"]
        assert task["job_id"] == c["job_id"]
        ack, expected = _commit_tile(cpu_ws, task, kernel=KERNEL)
        assert ack["payload"]["status"] == "committed"

    assert host.get(f"/api/v1/jobs/{c['job_id']}/result").content == struct.pack(
        f"<{len(expected)}H", *expected,
    )


def test_cancel_queued_job_leaves_running_job_and_worker_untouched(isolated_probe):
    host, _, events = isolated_probe
    with host.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        wid = _join(ws)
        a = host.post("/api/v1/jobs", json={
            "kernel": MONTE_CARLO, "size": 64, "iterations": 64, "scheduling": "single",
        }).json()
        b = host.post("/api/v1/jobs", json={
            "kernel": KERNEL, "size": 64, "iterations": 16, "scheduling": "single",
        }).json()
        task = _ready(ws, wid)["payload"]
        assert task["job_id"] == a["job_id"]

        cancelled = host.post(f"/api/v1/jobs/{b['job_id']}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"
        assert probe.JOB_ID == a["job_id"]
        assert probe.engine.queue_depth() == 0
        assert len(events.recent(event_type="job.cancelled", job_id=b["job_id"])) == 1

        ack, expected = _commit_tile(ws, task, kernel=MONTE_CARLO)
        assert ack["payload"]["status"] == "committed"

    assert host.get(f"/api/v1/jobs/{a['job_id']}").json()["job"]["status"] == "completed"
    assert host.get(f"/api/v1/jobs/{a['job_id']}/result").content == struct.pack(f"<{len(expected)}H", *expected)
    assert host.get(f"/api/v1/jobs/{b['job_id']}").json()["job"]["status"] == "cancelled"


def test_cancel_active_job_allows_same_worker_to_complete_next(isolated_probe):
    host, _, events = isolated_probe
    with host.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        worker_id = _join(ws)
        first = host.post("/api/v1/jobs", json={
            "kernel": MONTE_CARLO, "size": 64, "iterations": 16, "scheduling": "single",
        }).json()
        next_job = host.post("/api/v1/jobs", json={
            "kernel": KERNEL, "size": 64, "iterations": 16, "scheduling": "single",
        }).json()
        old_task = _ready(ws, worker_id)["payload"]
        assert old_task["job_id"] == first["job_id"]

        cancelled = host.post(f"/api/v1/jobs/{first['job_id']}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"

        ack, _ = _commit_tile(ws, old_task)
        assert ack["payload"]["status"] == "stale"
        task = _ready(ws, worker_id)["payload"]
        assert task["job_id"] == next_job["job_id"]
        ack, expected = _commit_tile(ws, task, kernel=KERNEL)
        assert ack["payload"]["status"] == "committed"

    assert len(events.recent(event_type="job.cancelled", job_id=first["job_id"])) == 1
    assert host.get(f"/api/v1/jobs/{next_job['job_id']}/result").content == struct.pack(
        f"<{len(expected)}H", *expected,
    )


def test_failed_and_cancelled_jobs_are_queryable_after_restart(isolated_probe, monkeypatch):
    host, store, _ = isolated_probe
    previous = EngineService(store=store)
    geometry = {"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16}
    failed = previous.create_job(geometry)["job_id"]
    previous.fail_job(failed, "job deadline exceeded")
    cancelled = previous.create_job(geometry)["job_id"]
    previous.cancel_job(cancelled)
    latest = previous.create_job(geometry)["job_id"]

    restored = EngineService(store=JobStore(store.path))
    restored.restore_all()
    assert restored.active_job_id() == latest
    monkeypatch.setattr(probe, "engine", restored)
    monkeypatch.setattr(probe, "JOB_ID", None)

    for job_id, status, error in (
        (failed, "failed", "job deadline exceeded"), (cancelled, "cancelled", None),
    ):
        url = f"/api/v1/jobs/{job_id}"
        detail = host.get(url)
        assert detail.status_code == 200
        assert detail.json()["job"]["status"] == status
        assert detail.json()["job"]["error"] == error
        assert host.get(f"{url}/result").status_code == 409
        events = host.get(f"{url}/events")
        assert events.status_code == 200
        assert json.loads(events.text.removeprefix("data: "))["status"] == status


def test_stale_attempt_cannot_commit_after_job_fails_and_next_job_takes_over(isolated_probe):
    host, _, _ = isolated_probe
    with host.websocket_connect("/ws/worker", headers=HEADERS) as slow_ws, \
            host.websocket_connect("/ws/worker", headers=HEADERS) as next_ws:
        slow_id = _join(slow_ws, backend="cpu")
        next_id = _join(next_ws, backend="webgpu")
        a = host.post("/api/v1/jobs", json={
            "kernel": MONTE_CARLO, "size": 64, "iterations": 16,
            "scheduling": "single", "backend_policy": "cpu", "deadline_ms": 1000,
        }).json()
        b = host.post("/api/v1/jobs", json={
            "kernel": MONTE_CARLO, "size": 64, "iterations": 64,
            "scheduling": "single", "backend_policy": "webgpu", "verify": "spot_check",
        }).json()

        old_task = _ready(slow_ws, slow_id)["payload"]
        assert old_task["job_id"] == a["job_id"]

        # Wait until A expires on deadline and WebGPU-required B takes over.
        _wait_until(lambda: probe.JOB_ID == b["job_id"], timeout=4.0)
        assert probe.engine.get_job(a["job_id"])["status"] == "failed"

        # Old worker submits its completed CPU tile for A while WebGPU job B is active.
        slow_ws.send_json(probe.message(
            "task.result",
            **{k: old_task[k] for k in probe.TASK_IDS},
            iterations=reference_monte_carlo_tile(old_task["input"]),
            compute_ms=1.0,
            backend="cpu",
        ))
        ack = slow_ws.receive_json()
        assert ack["payload"]["status"] == "stale"
        assert _ready(slow_ws, slow_id)["type"] == "worker.idle"

        # Stale submission must not affect B's progress, verification count, or slow worker's reliability.
        b_snap = host.get(f"/api/v1/jobs/{b['job_id']}").json()
        assert b_snap["job"]["committed_tasks"] == 0
        assert b_snap["report"]["spot_checked_tiles"] == 0
        assert probe.resources.workers[slow_id].rejected_results == 0

        # B runs and completes cleanly with reference output.
        task_b = _ready(next_ws, next_id)["payload"]
        assert task_b["job_id"] == b["job_id"]
        assert task_b["backend"] == "webgpu"
        ack_b, expected_b = _commit_tile(next_ws, task_b, kernel=MONTE_CARLO, backend="webgpu")
        assert ack_b["payload"]["status"] == "committed"

    done_b = host.get(f"/api/v1/jobs/{b['job_id']}").json()
    assert done_b["job"]["status"] == "completed"
    assert done_b["report"]["spot_checked_tiles"] == 1
    assert host.get(f"/api/v1/jobs/{b['job_id']}/result").content == struct.pack(f"<{len(expected_b)}H", *expected_b)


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
            lines = dict(
                line.split(": ", 1)
                for line in startup_log.read_text(encoding="utf-8").splitlines()
                if ": " in line
            )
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


def test_concurrent_keyed_submissions_share_one_job(isolated_probe, monkeypatch):
    host, store, _ = isolated_probe
    monkeypatch.setattr(probe, "MAX_QUEUE_DEPTH", 1)
    body = {"kernel": MONTE_CARLO, "size": 64, "iterations": 64}
    key = {"Idempotency-Key": "request-1"}
    path = "/api/v1/jobs/idempotent"
    assert host.post(path, json=body).status_code == 400
    assert host.post(path, json=body, headers=key).status_code == 409
    assert store.list_jobs() == []
    with host.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        _join(ws)
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(host.post, path, json=body, headers=key) for _ in range(2)]
            replies = [request.result(timeout=10) for request in requests]
        assert sorted(reply.status_code for reply in replies) == [200, 201]
        replay = next(reply for reply in replies if reply.status_code == 200)
        assert replay.headers["Idempotency-Replayed"] == "true"
        assert len({reply.json()["job_id"] for reply in replies}) == len(store.list_jobs()) == 1
        other = host.post("/api/v1/tokens", json={"name": "other", "scopes": ["jobs:write"]}).json()
        distinct = host.post("/api/v1/jobs", json=body, headers={**key, "x-host-token": other["token"]})
        assert distinct.status_code == 201 and distinct.json()["job_id"] != replay.json()["job_id"]
        assert host.post("/api/v1/jobs", json=body).status_code == 429
        assert host.post("/api/v1/jobs", json={**body, "iterations": 128}, headers=key).status_code == 409
        assert host.post("/api/v1/jobs", json=body, headers=key).status_code == 200
        assert host.post("/api/v1/jobs", json=body, headers={"Idempotency-Key": "x" * 129}).status_code == 400
    assert host.post("/api/v1/jobs", json=body, headers=key).json()["job_id"] == replay.json()["job_id"]
    job_id = replay.json()["job_id"]
    assert host.post(f"/api/v1/jobs/{job_id}/cancel").status_code == 200
    store.set_job_expiry(job_id, "2020-01-01T00:00:00+00:00")
    assert store.prune_expired_data()["pruned_jobs"] == 1
    probe.engine._jobs.pop(job_id)
    expired_replay = host.post("/api/v1/jobs", json=body, headers=key)
    assert expired_replay.status_code == 200
    assert expired_replay.json()["job_id"] == job_id and expired_replay.json()["data_pruned"]


@pytest.mark.parametrize("interruption", [None, "cancel", "deadline"])
def test_slow_spot_check_keeps_http_responsive_and_rechecks_attempt(isolated_probe, monkeypatch, interruption):
    host, store, _ = isolated_probe
    started, release = Event(), Event()

    def delayed_reference(*_args):
        started.set()
        assert release.wait(8), "Test never released the reference check"
        return True

    monkeypatch.setattr(engine_service, "verify_tile", delayed_reference)
    with host.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        worker_id = _join(ws)
        submission = {"kernel": MONTE_CARLO, "size": 64, "iterations": 64, "verify": "spot_check",
                      "scheduling": "single"}
        if interruption == "deadline":
            submission["deadline_ms"] = 1000
        accepted = host.post("/api/v1/jobs", json=submission)
        assert accepted.status_code == 201
        job_id = accepted.json()["job_id"]
        url = f"/api/v1/jobs/{job_id}"
        task = _ready(ws, worker_id)["payload"]
        ws.send_json(probe.message(
            "task.result", **{key: task[key] for key in probe.TASK_IDS},
            iterations=reference_monte_carlo_tile(task["input"]), compute_ms=1.0, backend="cpu",
        ))
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                assert started.wait(5)
                state = pool.submit(host.get, url).result(timeout=2).json()["job"]
                assert state["committed_tasks"] == 0
                if interruption == "cancel":
                    assert host.post(f"{url}/cancel").status_code == 200
                elif interruption == "deadline":
                    limit = time.monotonic() + 3
                    while state["status"] == "running" and time.monotonic() < limit:
                        time.sleep(0.05)
                        state = host.get(url).json()["job"]
                    assert state["status"] == "failed"
            finally:
                release.set()
        if interruption == "cancel":
            with pytest.raises(WebSocketDisconnect) as disconnected:
                ws.receive_json()
            assert disconnected.value.code == 1000
        else:
            ack = ws.receive_json()["payload"]
            assert ack["status"] == ("stale" if interruption else "committed")
        with store.connect() as db:
            tiles, checks = db.execute(
                "SELECT (SELECT COUNT(result) FROM tiles WHERE job_id=jobs.id), spot_checked_tiles "
                "FROM jobs WHERE id=?", (job_id,),
            ).fetchone()
        assert (tiles, checks) == ((0, 0) if interruption else (1, 1))


def test_sdk_replays_keyed_submission_after_coordinator_restart(tmp_path):
    database = tmp_path / "idempotency-restart.sqlite3"
    log = tmp_path / "startup.log"
    key = "retained-after-restart"
    with _restartable_coordinator(database, log) as (_, origin, token, join_code):
        host = SwarmClient(token, origin)
        scoped = host.create_token("app", scopes=["jobs:read", "jobs:write"])["token"]
        client = SwarmClient(scoped, origin)
        with connect(origin.replace("http:", "ws:", 1) + "/ws/worker", origin=origin, proxy=None) as ws:
            ws.send(json.dumps(probe.message("worker.hello", join_token=join_code, slots=1, kernels=[MONTE_CARLO])))
            assert json.loads(ws.recv())["type"] == "worker.accepted"
            original = client.submit(MONTE_CARLO, size=64, iterations=64, idempotency_key=key)
    with _restartable_coordinator(database, log) as (_, origin, _, _):
        client = SwarmClient(scoped, origin)
        replay = client.submit(MONTE_CARLO, size=64, iterations=64, idempotency_key=key)
        assert replay.job_id == original.job_id
        assert len(client.jobs()["jobs"]) == 1


def test_cli_filters_ppm_with_node_worker_and_replays_output(tmp_path):
    from benchmarks.local_cluster import WORKER, compute

    database = tmp_path / "frames.sqlite3"
    source = tmp_path / "source.ppm"
    output = tmp_path / "filtered.ppm"
    source.write_bytes(b"P6\n# sample frame\n2 2\n255\n" + bytes([
        0, 42, 255, 90, 42, 165, 180, 42, 75, 255, 42, 0,
    ]))
    expected = b"P6\n2 2\n255\n" + bytes([88, 42, 166, 116, 42, 138, 146, 42, 108, 173, 42, 81])
    with _restartable_coordinator(database, tmp_path / "startup.log") as (_, origin, token, join_code):
        env = dict(os.environ, SWARM_TOKEN=token, SWARM_ORIGIN=origin)
        command = [
            sys.executable, "-m", "packages.swarm_cli", "filter-frame", str(source), str(output),
            "--preset", "box_blur_3x3", "--backend", "cpu", "--idempotency-key", "frame-0001",
        ]
        socket_url = origin.replace("http:", "ws:", 1) + "/ws/worker"
        with connect(socket_url, origin=origin, proxy=None) as ws, subprocess.Popen(
            ["node", str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        ) as worker, ExitStack() as stack:
            ws.send(json.dumps(probe.message(
                "worker.hello", join_token=join_code, slots=1, kernels=["convolution.v1"], backend="cpu",
            )))
            accepted = json.loads(ws.recv(timeout=5))
            assert accepted["type"] == "worker.accepted"
            worker_id = accepted["payload"]["worker_id"]
            cli = stack.enter_context(subprocess.Popen(command, env=env, stdout=subprocess.PIPE, text=True))
            try:
                for _ in range(50):
                    ws.send(json.dumps(probe.message("worker.ready", worker_id=worker_id, free_slots=1)))
                    assignment = json.loads(ws.recv(timeout=5))
                    is_batch = isinstance(assignment, list)
                    if is_batch:
                        assignment, = assignment
                    if assignment["type"] == "task.assign":
                        break
                    time.sleep(0.1)
                assert assignment["type"] == "task.assign"
                task = assignment["payload"]
                result = compute(worker, {**task["input"], "kernel": "convolution.v1"})
                ws.send(encode_result_frame([{
                    **{field: task[field] for field in probe.TASK_IDS},
                    "values": result["iterations"], "compute_ms": result["compute_ms"], "backend": "cpu",
                }], dtype=DTYPE_UINT8, batch=is_batch))
                ack = json.loads(ws.recv(timeout=5))
                if is_batch:
                    ack, = ack
                assert ack["payload"]["status"] == "committed"
                stdout, _ = cli.communicate(timeout=15)
                assert cli.returncode == 0
                first = json.loads(stdout)
            finally:
                if cli.poll() is None:
                    cli.terminate()
                worker.terminate()
        assert output.read_bytes() == expected
        replay = subprocess.run(command, env=env, capture_output=True, text=True, check=True, timeout=15)
        assert json.loads(replay.stdout)["job_id"] == first["job_id"]
        assert output.read_bytes() == expected
        assert len(JobStore(database).list_jobs()) == 1


def test_live_restart_retains_remaining_deadline_and_promotes_queued_job(tmp_path):
    database = tmp_path / "deadline-restart.sqlite3"
    log = tmp_path / "startup.log"
    with _restartable_coordinator(database, log) as (process, origin, token, join_code):
        ws_url = origin.replace("http:", "ws:", 1) + "/ws/worker"
        with connect(ws_url, origin=origin, proxy=None) as ws:
            ws.send(json.dumps(probe.message(
                "worker.hello", join_token=join_code, slots=1, kernels=[MONTE_CARLO], backend="cpu",
            )))
            wid = json.loads(ws.recv(timeout=5))["payload"]["worker_id"]
            client = SwarmClient(token, origin)
            a = client.submit(MONTE_CARLO, size=128, iterations=16, scheduling="single", deadline_ms=3000)
            b = client.submit(MONTE_CARLO, size=64, iterations=64, scheduling="single", priority=80)
            original_deadline = a["deadline_at"]
            assert original_deadline is not None
            assert b["deadline_at"] is None
            ws.send(json.dumps(probe.message("worker.ready", worker_id=wid, free_slots=1)))
            assert json.loads(ws.recv(timeout=5))["type"] == "task.assign"
            time.sleep(0.8)
            process.kill()
            process.wait(timeout=5)

    with _restartable_coordinator(database, log) as (_, origin, token, join_code):
        client = SwarmClient(token, origin)
        # Keep zero workers connected; A must retain deadline_at and expire on the maintenance loop.
        assert client.status(a.job_id)["job"]["deadline_at"] == original_deadline
        _wait_until(lambda: client.status(a.job_id)["job"]["status"] == "failed", timeout=5.0, interval=0.1)
        assert client.status(a.job_id)["job"]["error"] == "job deadline exceeded"
        assert client.status(b.job_id)["job"]["queue_position"] == 0

        ws_url = origin.replace("http:", "ws:", 1) + "/ws/worker"
        with connect(ws_url, origin=origin, proxy=None) as ws:
            ws.send(json.dumps(probe.message(
                "worker.hello", join_token=join_code, slots=1, kernels=[MONTE_CARLO], backend="cpu",
            )))
            wid = json.loads(ws.recv(timeout=5))["payload"]["worker_id"]
            ws.send(json.dumps(probe.message("worker.ready", worker_id=wid, free_slots=1)))
            task = json.loads(ws.recv(timeout=5))["payload"]
            assert task["job_id"] == b.job_id
            values = reference_monte_carlo_tile(task["input"])
            ws.send(json.dumps(probe.message(
                "task.result",
                **{key: task[key] for key in probe.TASK_IDS},
                iterations=values,
                backend="cpu",
                compute_ms=1.0,
            )))
            assert json.loads(ws.recv(timeout=5))["payload"]["status"] == "committed"

        assert client.status(b.job_id)["job"]["status"] == "completed"
        assert client.result(b.job_id) == struct.pack(f"<{len(values)}H", *values)
