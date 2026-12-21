"""Regression tests for bounded SQLite terminal-job retention and safe restart recovery."""

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import os
import sqlite3
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from apps.coordinator.engine.job_store import JobStore
from apps.coordinator.engine.resources import ResourceManager
from apps.coordinator.engine.service import CONVOLUTION, EngineService, KERNEL, MONTE_CARLO
from benchmarks import lan_probe as probe


def _complete_job(engine: EngineService, store: JobStore, spec: dict, *, expires_at: str | None) -> str:
    created = engine.create_job(spec, allow_queue=False)
    jid = created["job_id"]
    while True:
        task = engine.on_worker_ready("w1", 1, 10.0)
        if task["type"] != "task.assign":
            break
        p = task["payload"]
        n = p["input"]["width"] * p["input"]["height"] * p["input"].get("channels", 1)
        ack = engine.on_worker_result(
            "w1",
            {
                "job_id": jid,
                "task_id": p["task_id"],
                "attempt_id": p["attempt_id"],
                "iterations": [1] * n,
                "compute_ms": 1.0,
            },
            10.1,
        )
        assert ack["payload"]["status"] == "committed"
    raw = engine.get_result_bytes(jid)
    store.save_result(
        job_id=jid,
        content_type="application/octet-stream",
        encoding="uint8" if spec["kernel"] == CONVOLUTION else "uint16-le",
        width=spec["image_width"],
        height=spec["image_height"],
        channels=spec.get("channels", 1),
        sha256="a" * 64,
        data=raw,
        expires_at=expires_at,
        verification_status="structurally_valid_unverified",
    )
    store.archive({"job": engine.get_job(jid), "report": {"sha256": "a" * 64}, "workers": []})
    store.set_job_expiry(jid, expires_at)
    return jid


def test_retention_prunes_expired_terminal_and_preserves_retained_and_active(tmp_path):
    db_path = tmp_path / "retention.sqlite3"
    store = JobStore(db_path)
    engine = EngineService(store=store, clock=lambda: 10.0)
    engine.on_worker_join("w1", [KERNEL, MONTE_CARLO, CONVOLUTION], 1)

    now = datetime.now(timezone.utc)
    past = (now - timedelta(hours=2)).isoformat()
    future = (now + timedelta(hours=2)).isoformat()
    conv_px = bytes([i & 0xFF for i in range(64 * 64 * 4)])
    conv_b64 = base64.b64encode(conv_px).decode("ascii")

    # 1. Expired completed convolution job (has input_json, tiles, job_results, reports)
    expired_conv = _complete_job(
        engine, store,
        {
            "kernel": CONVOLUTION, "image_width": 64, "image_height": 64,
            "channels": 4, "preset": "box_blur_3x3", "pixels_b64": conv_b64,
        },
        expires_at=past,
    )
    # 2. Retained completed job (future expiry)
    retained_mc = _complete_job(
        engine, store,
        {"kernel": MONTE_CARLO, "image_width": 64, "image_height": 64, "max_iterations": 64},
        expires_at=future,
    )
    # 3. Expired cancelled job with partial committed tile & no job_results row
    cancelled_id = engine.create_job(
        {"kernel": KERNEL, "image_width": 128, "image_height": 64, "max_iterations": 16}
    )["job_id"]
    first_t = engine.on_worker_ready("w1", 1, 10.0)["payload"]
    engine.on_worker_result(
        "w1",
        {"job_id": cancelled_id, "task_id": first_t["task_id"], "attempt_id": first_t["attempt_id"],
         "iterations": [0] * 4096, "compute_ms": 1.0},
        10.1,
    )
    engine.cancel_job(cancelled_id)
    store.set_job_expiry(cancelled_id, past)
    store.archive({"job": engine.get_job(cancelled_id), "report": None, "workers": []})

    # 4. Active running job with 1 committed tile and 1 retried tile
    active_id = engine.create_job(
        {"kernel": KERNEL, "image_width": 128, "image_height": 64, "max_iterations": 16},
        deadline_ms=60_000,
    )["job_id"]
    t1 = engine.on_worker_ready("w1", 1, 10.0)["payload"]
    engine.on_worker_result(
        "w1",
        {"job_id": active_id, "task_id": t1["task_id"], "attempt_id": t1["attempt_id"],
         "iterations": [2] * 4096, "compute_ms": 1.0},
        10.1,
    )
    t2 = engine.on_worker_ready("w1", 1, 10.2)["payload"]
    # Force an expiry value on the active row to prove double-guarding protects it.
    with store.connect() as db:
        db.execute("UPDATE jobs SET expires_at=? WHERE id=?", (past, active_id))

    # 5. Queued convolution job (must keep input_json across prune & restart)
    queued_id = engine.create_job(
        {
            "kernel": CONVOLUTION, "image_width": 64, "image_height": 64,
            "channels": 4, "preset": "box_blur_3x3", "pixels_b64": conv_b64,
        },
        allow_queue=True,
    )["job_id"]

    summary = store.prune_expired_data()
    assert summary["pruned_jobs"] == 2
    assert set(summary["pruned_job_ids"]) == {expired_conv, cancelled_id}
    assert summary["deleted_results"] == 1
    assert summary["deleted_tiles"] == 2
    assert summary["deleted_reports"] == 2
    assert summary["cleared_inputs"] == 1

    # Repeated cleanup is idempotent.
    second = store.prune_expired_data()
    assert second["pruned_jobs"] == 0
    assert second["deleted_results"] == 0
    assert second["deleted_tiles"] == 0
    assert second["deleted_reports"] == 0
    assert second["cleared_inputs"] == 0

    # Expired job keeps compact metadata, loses heavy rows.
    assert store.get_result(expired_conv) is None
    assert store.get_report(expired_conv) is None
    meta = store.get_terminal_job_metadata(expired_conv)
    assert meta is not None and meta["status"] == "completed" and meta["data_pruned"] is True
    assert store.get_result(cancelled_id) is None
    assert store.get_report(cancelled_id) is None

    # Retained completed job stays fully intact.
    assert store.get_result(retained_mc) is not None
    assert store.get_report(retained_mc) is not None

    # Active and queued jobs survive cleanup and restart with committed tile & retry state.
    restarted = EngineService(store=store, clock=lambda: 20.0)
    restored = restarted.restore_all()
    restored_by_id = {j["job_id"]: j for j in restored}
    assert active_id in restored_by_id
    assert queued_id in restored_by_id
    assert restored_by_id[active_id]["committed_tasks"] == 1
    assert restarted._jobs[active_id].attempts[t2["task_id"]] == 1
    assert restarted._jobs[queued_id].extra_input["pixels_b64"] == conv_b64


def test_restart_skips_pruned_terminal_convolution_job(tmp_path):
    store = JobStore(tmp_path / "pruned_latest.sqlite3")
    engine = EngineService(store=store, clock=lambda: 10.0)
    engine.on_worker_join("w1", [CONVOLUTION], 1)
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    conv_b64 = base64.b64encode(bytes([1, 2, 3, 4])).decode("ascii")
    _complete_job(
        engine, store,
        {"kernel": CONVOLUTION, "image_width": 2, "image_height": 2, "channels": 1, "preset": "box_blur_3x3", "pixels_b64": conv_b64},
        expires_at=past,
    )
    assert store.prune_expired_data()["pruned_jobs"] == 1
    restarted = EngineService(store=store, clock=lambda: 20.0)
    assert restarted.restore_all() == []


def test_api_shows_pruned_completed_metadata_and_404_result(monkeypatch, tmp_path):
    store = JobStore(tmp_path / "api_prune.sqlite3")
    engine = EngineService(store=store, clock=lambda: 10.0)
    engine.on_worker_join("w1", [KERNEL], 1)
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    jid = _complete_job(
        engine, store,
        {"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 64},
        expires_at=past,
    )
    monkeypatch.setattr(probe, "engine", engine)
    monkeypatch.setattr(probe, "JOB_ID", jid)
    report = probe.LanReport()
    report.kernel = KERNEL
    monkeypatch.setattr(probe, "report", report)
    monkeypatch.setattr(probe, "completed_results", {jid: {"data": b"\x00"}})
    monkeypatch.setattr(probe, "resources", ResourceManager(max_workers_per_participant=4))
    monkeypatch.setattr(probe, "rate_limiter", probe.SlidingWindowRateLimiter())

    summary = asyncio.run(probe._prune_expired_storage())
    assert summary["pruned_jobs"] == 1
    assert jid not in probe.completed_results
    assert jid not in engine._jobs

    with TestClient(probe.app, client=("127.0.0.1", 50000)) as host:
        host.headers["x-host-token"] = probe.HOST_TOKEN
        status = host.get(f"/api/v1/jobs/{jid}")
        assert status.status_code == 200
        assert status.json()["job"]["data_pruned"] is True
        assert status.json()["report"] is None
        stream = host.get(f"/api/v1/jobs/{jid}/events")
        assert stream.status_code == 200
        assert '"status": "completed"' in stream.text and '"data_pruned": true' in stream.text
        assert host.get(f"/api/v1/jobs/{jid}/result").status_code == 404
        assert host.get("/benchmark/image").status_code == 409
        listed = host.get("/api/v1/jobs").json()["jobs"]
        assert any(row["job_id"] == jid and row["data_pruned"] is True for row in listed)


def test_coordinator_restart_keeps_saved_result_expiry(tmp_path):
    db_path = tmp_path / "restart.sqlite3"
    store = JobStore(db_path)
    engine = EngineService(store=store, clock=lambda: 10.0)
    engine.on_worker_join("w1", [MONTE_CARLO], 1)
    expiry = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    jid = _complete_job(
        engine, store,
        {"kernel": MONTE_CARLO, "image_width": 64, "image_height": 64, "max_iterations": 64},
        expires_at=expiry,
    )

    subprocess.run(
        [sys.executable, "-c", "import benchmarks.lan_probe"],
        env=dict(os.environ, SWARM_DB=str(db_path), SWARM_RESULT_TTL_SECONDS="86400"),
        stdout=subprocess.DEVNULL, check=True, timeout=20,
    )

    assert store.get_result(jid)["expires_at"] == expiry
    assert store.prune_expired_data()["pruned_job_ids"] == [jid]


def test_legacy_db_migrates_and_legacy_result_expiry_prunes_tiles(tmp_path):
    db_path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db_path) as db:
        db.executescript("""
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY, kernel TEXT NOT NULL, width INTEGER NOT NULL,
                height INTEGER NOT NULL, iterations INTEGER NOT NULL, created_at TEXT NOT NULL,
                status TEXT NOT NULL, error TEXT, scheduling TEXT NOT NULL
            );
            CREATE TABLE tiles (
                job_id TEXT NOT NULL, tile_id TEXT NOT NULL, attempts INTEGER NOT NULL,
                result BLOB, PRIMARY KEY (job_id, tile_id)
            );
            CREATE TABLE reports (job_id TEXT PRIMARY KEY, snapshot TEXT NOT NULL);
            CREATE TABLE job_results (
                job_id TEXT PRIMARY KEY, content_type TEXT NOT NULL, encoding TEXT NOT NULL,
                width INTEGER NOT NULL, height INTEGER NOT NULL, channels INTEGER NOT NULL DEFAULT 1,
                sha256 TEXT NOT NULL, data BLOB NOT NULL, created_at TEXT NOT NULL, expires_at TEXT
            );
        """)
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        db.execute(
            "INSERT INTO jobs VALUES ('old-1','monte-carlo.v1',64,64,64,'2026-01-01T00:00:00+00:00','completed',NULL,'adaptive')"
        )
        db.execute("INSERT INTO tiles VALUES ('old-1','old-1:0:0',1,?)", (b"\x00" * 8192,))
        db.execute("INSERT INTO reports VALUES ('old-1','{}')")
        db.execute(
            "INSERT INTO job_results VALUES ('old-1','application/octet-stream','uint16-le',64,64,1,'abc',?, '2026-01-01T00:00:00+00:00', ?)",
            (b"\x00" * 8192, past),
        )
        db.commit()

    store = JobStore(db_path)
    summary = store.prune_expired_data()
    assert summary["pruned_jobs"] == 1
    assert summary["deleted_results"] == 1
    assert summary["deleted_tiles"] == 1
    assert summary["deleted_reports"] == 1


def test_legacy_job_results_verification_status_backfill(tmp_path):
    db_path = tmp_path / "backfill.sqlite3"
    with sqlite3.connect(db_path) as db:
        db.executescript("""
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY, kernel TEXT NOT NULL, width INTEGER NOT NULL,
                height INTEGER NOT NULL, iterations INTEGER NOT NULL, created_at TEXT NOT NULL,
                status TEXT NOT NULL, error TEXT, scheduling TEXT NOT NULL,
                verification_status TEXT NOT NULL DEFAULT 'unverified'
            );
            CREATE TABLE job_results (
                job_id TEXT PRIMARY KEY, content_type TEXT NOT NULL, encoding TEXT NOT NULL,
                width INTEGER NOT NULL, height INTEGER NOT NULL, channels INTEGER NOT NULL DEFAULT 1,
                sha256 TEXT NOT NULL, data BLOB NOT NULL, created_at TEXT NOT NULL, expires_at TEXT
            );
        """)
        db.execute(
            "INSERT INTO jobs VALUES ('j-match','monte-carlo.v1',64,64,64,'2026-01-01T00:00:00+00:00','completed',NULL,'single','reference_matched')"
        )
        db.execute(
            "INSERT INTO jobs VALUES ('j-unv','monte-carlo.v1',64,64,64,'2026-01-01T00:00:00+00:00','completed',NULL,'single','unverified')"
        )
        db.execute(
            "INSERT INTO job_results VALUES ('j-match','application/octet-stream','uint16-le',64,64,1,'a',?, '2026-01-01T00:00:00+00:00', NULL)",
            (b"\x00" * 16,),
        )
        db.execute(
            "INSERT INTO job_results VALUES ('j-unv','application/octet-stream','uint16-le',64,64,1,'b',?, '2026-01-01T00:00:00+00:00', NULL)",
            (b"\x00" * 16,),
        )
        db.commit()

    store = JobStore(db_path)
    assert store.get_result("j-match")["verification_status"] == "reference_matched"
    assert store.get_result("j-unv")["verification_status"] == "unverified"
