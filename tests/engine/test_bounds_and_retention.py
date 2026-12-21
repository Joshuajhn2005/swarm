"""Tests for bounded terminal job eviction, queue depth cap, retention, and SQLite backup."""

from fastapi.testclient import TestClient
import pytest

from apps.coordinator.engine.job_store import JobStore
from apps.coordinator.engine.resources import ResourceManager
from apps.coordinator.engine.service import EngineService, KERNEL
from benchmarks import lan_probe as probe
from scripts.backup_db import backup_sqlite

HEADERS = {"origin": "http://testserver"}


def test_evict_terminal_jobs_keeps_active_queued_and_excluded():
    engine = EngineService()
    j1 = engine.create_job({"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16})
    engine.cancel_job(j1["job_id"])
    j2 = engine.create_job({"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16})
    engine.cancel_job(j2["job_id"])
    j3 = engine.create_job({"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16})
    engine.cancel_job(j3["job_id"])
    active = engine.create_job({"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16})
    queued = engine.create_job({"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16}, allow_queue=True)

    removed = engine.evict_terminal_jobs(max_retained=1, exclude={j1["job_id"]})
    assert removed == 1
    assert j1["job_id"] in engine._jobs
    assert j2["job_id"] not in engine._jobs
    assert j3["job_id"] in engine._jobs
    assert active["job_id"] in engine._jobs
    assert queued["job_id"] in engine._jobs


def test_queue_depth_cap_returns_429(monkeypatch, tmp_path):
    store = JobStore(tmp_path / "cap.sqlite3")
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
    monkeypatch.setattr(probe, "MAX_QUEUE_DEPTH", 1)

    with TestClient(probe.app, client=("127.0.0.1", 50000)) as host:
        host.headers["x-host-token"] = probe.HOST_TOKEN
        with host.websocket_connect("/ws/worker", headers=HEADERS) as ws:
            ws.send_json({"v": 1, "type": "worker.hello", "payload": {
                "join_token": probe.JOIN_TOKEN, "slots": 1, "kernels": [KERNEL]
            }})
            assert ws.receive_json()["type"] == "worker.accepted"

            r1 = host.post("/api/v1/jobs", json={"kernel": KERNEL, "size": 64, "iterations": 16})
            r2 = host.post("/api/v1/jobs", json={"kernel": KERNEL, "size": 64, "iterations": 16})
            r3 = host.post("/api/v1/jobs", json={"kernel": KERNEL, "size": 64, "iterations": 16})
            assert r1.status_code == 201
            assert r2.status_code == 201
            assert r3.status_code == 429


def test_backup_db_creates_verified_copy(tmp_path):
    src = tmp_path / "live.sqlite3"
    dst = tmp_path / "backup.sqlite3"
    store = JobStore(src)
    engine = EngineService(store=store)
    created = engine.create_job({"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 16})
    backup_sqlite(src, dst)
    assert dst.exists()
    copied_store = JobStore(dst)
    assert copied_store.get_job_owner(created["job_id"]) == "host"
    with pytest.raises(FileExistsError):
        backup_sqlite(src, dst)
