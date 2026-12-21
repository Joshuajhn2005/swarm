import sqlite3

import pytest

from apps.coordinator.engine.job_store import JobStore
from apps.coordinator.engine.service import EngineService, KERNEL


def new_job(engine):
    return engine.create_job({
        "kernel": KERNEL, "image_width": 128, "image_height": 128,
        "max_iterations": 64,
    }, scheduling="fixed")["job_id"]


def test_backend_policy_migrates_and_survives_restart(tmp_path):
    path = tmp_path / "previous.sqlite3"
    store = JobStore(path)
    new_job(EngineService(store=store))
    with store.connect() as db:
        db.execute("ALTER TABLE jobs DROP COLUMN backend_policy")
        db.execute("ALTER TABLE jobs DROP COLUMN verification_mode")
        db.execute("ALTER TABLE jobs DROP COLUMN spot_checked_tiles")
    restored = EngineService(store=JobStore(path))
    old = restored.restore_latest()[0]
    assert restored.get_job(old)["backend_policy"] == "auto"
    assert restored.get_job(old)["spot_checked_tiles"] == 0
    restored.cancel_job(old)
    job = restored.create_job({"kernel":"monte-carlo.v1", "image_width":64,
        "image_height":64, "max_iterations":64}, backend_policy="webgpu")
    resumed = EngineService(store=JobStore(path))
    resumed.restore_latest()
    assert resumed.get_job(job["job_id"])["backend_policy"] == "webgpu"


def test_legacy_result_uses_persisted_job_verification(tmp_path):
    path = tmp_path / "previous.sqlite3"
    store = JobStore(path)
    job_id = new_job(EngineService(store=store))
    store.finish(job_id, "completed", None, verification_status="reference_matched")
    store.save_result(
        job_id=job_id, content_type="application/octet-stream", encoding="uint16-le",
        width=128, height=128, channels=1, sha256="a" * 64, data=b"\x00" * (128 * 128 * 2),
    )
    with store.connect() as db:
        db.execute("ALTER TABLE job_results DROP COLUMN verification_status")

    migrated = JobStore(path)
    assert migrated.get_result(job_id)["verification_status"] == "reference_matched"
    assert JobStore(path).get_result(job_id)["verification_status"] == "reference_matched"

    with migrated.connect() as db:
        db.execute("UPDATE job_results SET verification_status='checksum_mismatch' WHERE job_id=?", (job_id,))
    assert migrated.get_result(job_id)["verification_status"] == "checksum_mismatch"


def commit(engine, worker, task, now, value):
    data = task["payload"]
    result = {name: data[name] for name in ("job_id", "task_id", "attempt_id")}
    result.update(iterations=[value] * 4096, compute_ms=1)
    return engine.on_worker_result(worker, result, now)["payload"]["status"]


def test_restart_preserves_tiles_and_invalidates_attempts(tmp_path):
    path = tmp_path / "job.sqlite3"
    engine = EngineService(store=JobStore(path))
    jid = new_job(engine)
    engine.on_worker_join("old", [KERNEL], 1)
    first, unfinished = engine.claim_batch("old", 2, 1)
    assert commit(engine, "old", first, 2, 10) == "committed"

    resumed = EngineService(store=JobStore(path))
    assert resumed.restore_latest() == (jid, (128, 64), "fixed")
    assert resumed.get_job(jid)["committed_tasks"] == 1
    assert resumed.committed_pixels(jid) == 4096
    resumed.on_worker_join("new", [KERNEL], 1)
    assert commit(resumed, "new", unfinished, 3, 20) == "stale"
    batch = resumed.claim_batch("new", 4, 4)
    assert len(batch) == 3
    assert batch[0]["payload"]["task_id"] == unfinished["payload"]["task_id"]
    assert batch[0]["payload"]["attempt_id"] != unfinished["payload"]["attempt_id"]
    for tile in batch:
        assert commit(resumed, "new", tile, 5, 20) == "committed"
    assert commit(resumed, "new", batch[-1], 6, 20) == "stale"

    completed = EngineService(store=JobStore(path))
    completed.restore_latest()
    assert completed.get_job(jid)["status"] == "completed"
    assert completed.get_image(jid)[:128] == [10]*64 + [20]*64


def test_reused_tile_connection_commits_and_recovers_after_rollback(tmp_path):
    store = JobStore(tmp_path / "writer.sqlite3")
    job_id = new_job(EngineService(store=store))
    tile_id = f"{job_id}:0:0"
    with store.connect() as db:
        db.execute("""CREATE TRIGGER abort_completion BEFORE UPDATE OF status ON jobs
            WHEN NEW.status = 'completed'
            BEGIN SELECT RAISE(ABORT, 'test write failure'); END""")

    with store.keep_tile_connection():
        store.claim(job_id, [tile_id])
        with pytest.raises(sqlite3.IntegrityError, match="test write failure"):
            store.commit(job_id, tile_id, [1], complete=True)
        with store.connect() as reader:
            assert reader.execute("SELECT attempts, result FROM tiles").fetchone() == (1, None)
            reader.execute("DROP TRIGGER abort_completion")
        store.commit(job_id, tile_id, [2], complete=False)
        with pytest.raises(RuntimeError, match="already committed"):
            store.commit(job_id, tile_id, [3], complete=False)
        with store.connect() as reader:
            assert reader.execute("SELECT attempts, result FROM tiles").fetchone() == (1, b"\x02\x00")


def test_retry_budget_survives_restart(tmp_path):
    store = JobStore(tmp_path / "retry.sqlite3")
    engine = EngineService(store=store, max_attempts=1)
    jid = new_job(engine)
    engine.on_worker_join("worker", [KERNEL], 1)
    engine.claim_batch("worker", 1, 1)
    resumed = EngineService(store=store, max_attempts=1)
    resumed.restore_latest()
    assert resumed.get_job(jid)["status"] == "failed"
    assert "retry budget" in resumed.get_job(jid)["error"]


def test_restore_queue_recognizes_claims_in_older_database(tmp_path):
    store = JobStore(tmp_path / "older-queue.sqlite3")
    engine = EngineService(store=store)
    active_id = new_job(engine)
    engine.on_worker_join("worker", [KERNEL], 1)
    engine.claim_batch("worker", 1, 1)
    assert store.list_jobs(status="running")[0]["id"] == active_id
    store.set_status(active_id, "queued")
    queued = engine.create_job(
        {"kernel": KERNEL, "image_width": 64, "image_height": 64, "max_iterations": 64},
        allow_queue=True, priority=100,
    )

    recovered = EngineService(store=store)
    recovered.restore_all()
    assert recovered.active_job_id() == active_id
    assert recovered.get_job(active_id)["status"] == "running"
    assert recovered.get_job(queued["job_id"])["queue_position"] == 1


def test_pause_drains_current_tiles_and_cancel_is_saved(tmp_path):
    store = JobStore(tmp_path / "controls.sqlite3")
    engine = EngineService(store=store)
    jid = new_job(engine)
    engine.on_worker_join("worker", [KERNEL], 1)
    tile, = engine.claim_batch("worker", 1, 1)
    assert engine.set_paused(jid, True)["paused"]
    assert commit(engine, "worker", tile, 2, 0) == "committed"
    assert engine.claim_batch("worker", 1, 3) == []
    engine.set_paused(jid, False)
    tile, = engine.claim_batch("worker", 1, 4)
    engine.cancel_job(jid)
    assert commit(engine, "worker", tile, 5, 0) == "stale"
    restored = EngineService(store=store)
    restored.restore_latest()
    assert restored.get_job(jid)["status"] == "cancelled"
    assert restored.get_job(jid)["committed_tasks"] == 1
