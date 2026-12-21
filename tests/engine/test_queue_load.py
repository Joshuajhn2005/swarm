"""Focused unit tests for benchmarks.queue_load fault tracking and verification."""

import sqlite3
import subprocess
import sys
import time

import pytest

from benchmarks.queue_load import (
    FaultTracker,
    _inspect_database,
    _verify_fault_recovery,
)


def _task(job_id: str, tile_id: str, attempt_id: str, width: int = 256) -> dict:
    return {
        "v": 1,
        "type": "task.assign",
        "payload": {
            "job_id": job_id,
            "task_id": tile_id,
            "attempt_id": attempt_id,
            "input": {"image_width": width},
        },
    }


def _create_queue_db(path, *, job_id: str, size: int, tile_id: str, attempts: int, committed: bool, blob_size: int):
    expected = (size // 64) ** 2
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE jobs (id TEXT PRIMARY KEY, status TEXT NOT NULL);
            CREATE TABLE tiles (
                job_id TEXT NOT NULL,
                tile_id TEXT NOT NULL,
                attempts INTEGER NOT NULL,
                result BLOB,
                PRIMARY KEY (job_id, tile_id)
            );
            CREATE TABLE job_results (job_id TEXT PRIMARY KEY);
        """)
        db.execute("INSERT INTO jobs (id, status) VALUES (?, 'completed')", (job_id,))
        db.execute("INSERT INTO job_results (job_id) VALUES (?)", (job_id,))
        for idx in range(expected):
            tid = tile_id if idx == 0 else f"tile-{idx}"
            if idx == 0:
                blob = (b"\x01" * blob_size) if committed else None
                db.execute(
                    "INSERT INTO tiles (job_id, tile_id, attempts, result) VALUES (?, ?, ?, ?)",
                    (job_id, tid, attempts, blob),
                )
            else:
                db.execute(
                    "INSERT INTO tiles (job_id, tile_id, attempts, result) VALUES (?, ?, 1, ?)",
                    (job_id, tid, b"\x00" * (64 * 64 * 2)),
                )


def test_fault_tracker_records_recovery_and_batch():
    tracker = FaultTracker(target_size=256, fault_after_seconds=0.0, reconnect_delay_seconds=0.0)
    tracker.arm(time.monotonic())

    # Skips non-target size.
    assert not tracker.try_trigger("w-orig", [_task("j-small", "t0", "a0", width=64)])
    # Triggers on target size (batch of 2).
    batch = [_task("j-1", "t0", "att-old-0"), _task("j-1", "t1", "att-old-1")]
    assert tracker.try_trigger("w-orig", batch)
    assert not tracker.try_trigger("w-orig", batch)
    tracker.mark_disconnected()

    # Survivor works during outage and receives reassigned tiles.
    tracker.record_commit("w-surv", _task("j-1", "t5", "att-other")["payload"], role="survivor")
    tracker.record_assignment("w-surv", _task("j-1", "t0", "att-new-0")["payload"])
    tracker.record_commit("w-surv", _task("j-1", "t0", "att-new-0")["payload"], role="survivor")

    tracker.record_reconnect("w-ret")
    tracker.record_assignment("w-ret", _task("j-1", "t1", "att-new-1")["payload"], is_reconnected=True)
    tracker.record_commit(
        "w-ret", _task("j-1", "t1", "att-new-1")["payload"], role="fault-target", is_reconnected=True
    )

    summary = tracker.snapshot()
    _verify_fault_recovery(summary)
    assert summary["affected_job_id"] == "j-1"
    assert summary["affected_tile_id"] == "t0"
    assert summary["old_attempt_id"] == "att-old-0"
    assert summary["replacement_attempt_id"] == "att-new-0"
    assert summary["replacement_worker_id"] == "w-surv"
    assert summary["time_to_reassignment_seconds"] >= 0.0
    assert summary["survivor_tiles_during_outage"] == 2
    assert summary["returning_worker_contributed"] is True
    assert summary["returning_worker_committed_tiles"] == 1
    assert summary["interrupted_tiles"][1]["reassigned_by_returning_worker"] is True


def test_fault_verification_rejects_incomplete_recovery():
    tracker = FaultTracker(target_size=256, fault_after_seconds=0.0, reconnect_delay_seconds=0.0)
    tracker.arm(time.monotonic())
    assert tracker.try_trigger("w-orig", [_task("j-1", "t0", "att-old")])
    tracker.mark_disconnected()
    with pytest.raises(RuntimeError, match="did not reconnect"):
        _verify_fault_recovery(tracker.snapshot())

    tracker.record_reconnect("w-ret")
    with pytest.raises(RuntimeError, match="did not commit"):
        _verify_fault_recovery(tracker.snapshot())

    tracker.record_commit("w-ret", _task("j-1", "t9", "att-ret")["payload"], role="fault-target", is_reconnected=True)
    tracker.record_assignment("w-surv", _task("j-1", "t0", "att-old")["payload"])
    with pytest.raises(RuntimeError, match="distinct replacement attempt"):
        _verify_fault_recovery(tracker.snapshot())


def test_inspect_database_validates_single_commit_and_retry(tmp_path):
    db_ok = tmp_path / "ok #1 %.sqlite3"
    _create_queue_db(db_ok, job_id="j-1", size=256, tile_id="0-0", attempts=2, committed=True, blob_size=8192)
    fault = {"interrupted_tiles": [{"job_id": "j-1", "tile_id": "0-0"}]}
    stats = _inspect_database(db_ok, [{"job_id": "j-1", "size": 256}], fault)
    assert stats["retried_tiles"] == 1
    assert stats["total_retry_attempts"] == 1
    assert stats["tiles_uncommitted"] == 0
    assert fault["interrupted_tiles"][0]["sqlite_row_count"] == 1
    assert fault["interrupted_tiles"][0]["sqlite_committed"] == 1
    assert fault["interrupted_tiles"][0]["sqlite_attempts"] == 2
    assert fault["interrupted_tiles"][0]["sqlite_result_bytes"] == 8192

    db_single = tmp_path / "single.sqlite3"
    _create_queue_db(db_single, job_id="j-1", size=256, tile_id="0-0", attempts=1, committed=True, blob_size=8192)
    with pytest.raises(RuntimeError, match="SQLite check failed"):
        _inspect_database(db_single, [{"job_id": "j-1", "size": 256}], {"interrupted_tiles": [{"job_id": "j-1", "tile_id": "0-0"}]})

    db_null = tmp_path / "null.sqlite3"
    _create_queue_db(db_null, job_id="j-1", size=256, tile_id="0-0", attempts=2, committed=False, blob_size=8192)
    with pytest.raises(RuntimeError, match="Unexpected SQLite tile counts"):
        _inspect_database(db_null, [{"job_id": "j-1", "size": 256}], {"interrupted_tiles": [{"job_id": "j-1", "tile_id": "0-0"}]})


def test_cli_fault_argument_validation(tmp_path):
    out = tmp_path / "never.json"
    bad_cases = [
        ["--disconnect-worker", "--workers", "1"],
        ["--disconnect-worker", "--workers", "2", "--fault-after-seconds", "301"],
        ["--disconnect-worker", "--workers", "2", "--reconnect-delay-seconds", "61"],
    ]
    for args in bad_cases:
        proc = subprocess.run(
            [sys.executable, "-m", "benchmarks.queue_load", str(out), *args],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 2
        assert not out.exists()
