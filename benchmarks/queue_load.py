"""Measure a bounded queue through the installed SWARM API and real Node workers."""

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import time

from benchmarks.local_cluster import compute
from benchmarks.loopback_scheduler import MODES, request, run_worker, work
from benchmarks.lan_report import MONTE_CARLO_REFERENCES
from swarm import SwarmClient


KERNEL = "monte-carlo.v1"
SAMPLES = {256: 1024, 512: 1024, 1024: 4096}
LAUNCHER = """
import socket
import uvicorn
from apps.coordinator.server import app
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    print(f"Benchmark port: {listener.getsockname()[1]}", flush=True)
    config = uvicorn.Config(app, proxy_headers=False, access_log=False, log_level="error")
    uvicorn.Server(config).run(sockets=[listener])
"""


@contextmanager
def coordinator(database, workers):
    env = dict(os.environ, SWARM_DB=str(database), SWARM_MAX_WORKERS=str(workers),
               SWARM_RELAY_KEY="", SWARM_RELAY_ORIGIN="")
    keys = {"Benchmark port", "Join code", "Host control token"}
    config = {}
    ready = Event()
    with subprocess.Popen([sys.executable, "-I", "-X", "utf8", "-u", "-c", LAUNCHER],
                          env=env, stdout=subprocess.PIPE, text=True, encoding="utf-8") as process:
        def read_output():
            for line in process.stdout:
                key, _, value = line.strip().partition(": ")
                if key in keys and not ready.is_set():
                    config[key] = value
                    if keys <= config.keys():
                        ready.set()
            ready.set()

        reader = Thread(target=read_output, daemon=True)
        reader.start()
        try:
            if not ready.wait(15) or not keys <= config.keys():
                raise RuntimeError("Benchmark coordinator did not report startup")
            port = int(config["Benchmark port"])
            deadline = time.monotonic() + 10
            while True:
                try:
                    request(port, "/readyz")
                    break
                except OSError:
                    if process.poll() is not None or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
            yield port, config["Host control token"], config["Join code"]
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            reader.join(timeout=5)


def _iso_now():
    return datetime.now(timezone.utc).isoformat()


def _stat_db(database):
    wal = Path(f"{database}-wal")
    return (
        database.stat().st_size if database.exists() else 0,
        wal.stat().st_size if wal.exists() else 0,
    )


class FaultTracker:
    """Thread-safe recorder for a single planned worker disconnect/reconnect."""

    def __init__(self, *, target_size, fault_after_seconds, reconnect_delay_seconds):
        self.target_size = target_size
        self.fault_after_seconds = fault_after_seconds
        self.reconnect_delay_seconds = reconnect_delay_seconds
        self.lock = Lock()
        self.started_at = None
        self.disconnected_at = None
        self.fault_triggered = Event()
        self.fault_disconnected = Event()
        self.reassigned = Event()
        self.reconnected = Event()
        self.returning_contributed = Event()
        self.interrupted_map = {}
        self.interrupted_tiles = []
        self.original_worker_id = None
        self.reconnected_worker_id = None
        self.disconnected_at_iso = None
        self.reconnected_at_iso = None
        self.outage_seconds = None
        self.survivor_tiles_during_outage = 0
        self.survivor_outage_sample = []
        self.original_worker_committed_tiles = 0
        self.returning_worker_committed_tiles = 0
        self.returning_worker_jobs = set()
        self.returning_worker_first_commit = None
        self.survivor_committed_tiles = {}

    def arm(self, started_at):
        with self.lock:
            self.started_at = started_at

    def try_trigger(self, worker_id, tasks):
        with self.lock:
            if self.fault_triggered.is_set() or self.started_at is None:
                return False
            now = time.monotonic()
            if now < self.started_at + self.fault_after_seconds:
                return False
            if not any(item["payload"]["input"].get("image_width") == self.target_size for item in tasks):
                return False
            self.original_worker_id = worker_id
            self.disconnected_at = now
            self.disconnected_at_iso = _iso_now()
            for item in tasks:
                payload = item["payload"]
                entry = {
                    "job_id": payload["job_id"],
                    "tile_id": payload["task_id"],
                    "old_attempt_id": payload["attempt_id"],
                    "batch_size": len(tasks),
                    "image_width": payload["input"].get("image_width"),
                    "assigned_at_iso": self.disconnected_at_iso,
                    "replacement_worker_id": None,
                    "replacement_attempt_id": None,
                    "reassigned_at_iso": None,
                    "time_to_reassignment_seconds": None,
                    "replacement_committed": False,
                    "replacement_committed_at_iso": None,
                }
                self.interrupted_map[(entry["job_id"], entry["tile_id"])] = entry
                self.interrupted_tiles.append(entry)
            self.fault_triggered.set()
            primary = self.interrupted_tiles[0]
            print(
                f"[fault] disconnecting worker {worker_id[:8]} on job {primary['job_id'][:8]} "
                f"tile {primary['tile_id']} attempt {primary['old_attempt_id'][:8]} "
                f"(batch={len(tasks)})",
                flush=True,
            )
            return True

    def mark_disconnected(self):
        self.fault_disconnected.set()

    def record_assignment(self, worker_id, payload, *, is_reconnected=False):
        key = (payload["job_id"], payload["task_id"])
        with self.lock:
            entry = self.interrupted_map.get(key)
            if entry is not None and entry["replacement_attempt_id"] is None:
                now = time.monotonic()
                entry["replacement_worker_id"] = worker_id
                entry["replacement_attempt_id"] = payload["attempt_id"]
                entry["reassigned_at_iso"] = _iso_now()
                entry["reassigned_by_returning_worker"] = is_reconnected
                entry["time_to_reassignment_seconds"] = round(now - self.disconnected_at, 4)
                primary = self.interrupted_tiles[0]
                if entry is primary:
                    self.reassigned.set()
                    print(
                        f"[fault] reassigned job {entry['job_id'][:8]} tile {entry['tile_id']} "
                        f"to worker {worker_id[:8]} attempt {entry['replacement_attempt_id'][:8]} "
                        f"in {entry['time_to_reassignment_seconds']:.3f}s",
                        flush=True,
                    )

    def record_reconnect(self, worker_id):
        with self.lock:
            now = time.monotonic()
            self.reconnected_worker_id = worker_id
            self.reconnected_at_iso = _iso_now()
            self.outage_seconds = round(now - self.disconnected_at, 4) if self.disconnected_at is not None else None
            self.reconnected.set()
            print(
                f"[fault] reconnected as worker {worker_id[:8]} after {self.outage_seconds:.3f}s outage",
                flush=True,
            )

    def record_commit(self, worker_id, payload, *, role, is_reconnected=False):
        key = (payload["job_id"], payload["task_id"])
        now_iso = _iso_now()
        with self.lock:
            entry = self.interrupted_map.get(key)
            if entry is not None and entry["replacement_attempt_id"] == payload["attempt_id"]:
                entry["replacement_committed"] = True
                entry["replacement_committed_at_iso"] = now_iso
            if role == "survivor":
                self.survivor_committed_tiles[worker_id] = self.survivor_committed_tiles.get(worker_id, 0) + 1
                if self.fault_disconnected.is_set() and not self.reconnected.is_set():
                    self.survivor_tiles_during_outage += 1
                    if len(self.survivor_outage_sample) < 10:
                        self.survivor_outage_sample.append({
                            "worker_id": worker_id,
                            "job_id": payload["job_id"],
                            "tile_id": payload["task_id"],
                            "attempt_id": payload["attempt_id"],
                        })
            elif is_reconnected:
                self.returning_worker_committed_tiles += 1
                self.returning_worker_jobs.add(payload["job_id"])
                if self.returning_worker_first_commit is None:
                    self.returning_worker_first_commit = {
                        "worker_id": worker_id,
                        "job_id": payload["job_id"],
                        "tile_id": payload["task_id"],
                        "attempt_id": payload["attempt_id"],
                        "committed_at_iso": now_iso,
                    }
                    self.returning_contributed.set()
                    print(
                        f"[fault] returning worker {worker_id[:8]} committed job "
                        f"{payload['job_id'][:8]} tile {payload['task_id']}",
                        flush=True,
                    )
            else:
                self.original_worker_committed_tiles += 1

    def snapshot(self):
        with self.lock:
            primary = self.interrupted_tiles[0] if self.interrupted_tiles else None
            return {
                "fault_after_seconds": self.fault_after_seconds,
                "reconnect_delay_seconds": self.reconnect_delay_seconds,
                "target_size": self.target_size,
                "triggered": self.fault_triggered.is_set(),
                "disconnected": self.fault_disconnected.is_set(),
                "reconnected": self.reconnected.is_set(),
                "returning_worker_contributed": self.returning_contributed.is_set(),
                "original_worker_id": self.original_worker_id,
                "reconnected_worker_id": self.reconnected_worker_id,
                "disconnected_at": self.disconnected_at_iso,
                "reconnected_at": self.reconnected_at_iso,
                "outage_seconds": self.outage_seconds,
                "affected_job_id": primary["job_id"] if primary else None,
                "affected_tile_id": primary["tile_id"] if primary else None,
                "old_attempt_id": primary["old_attempt_id"] if primary else None,
                "replacement_worker_id": primary["replacement_worker_id"] if primary else None,
                "replacement_attempt_id": primary["replacement_attempt_id"] if primary else None,
                "time_to_reassignment_seconds": primary["time_to_reassignment_seconds"] if primary else None,
                "replacement_committed": primary["replacement_committed"] if primary else False,
                "interrupted_tiles": [dict(item) for item in self.interrupted_tiles],
                "survivor_tiles_during_outage": self.survivor_tiles_during_outage,
                "survivor_outage_sample": list(self.survivor_outage_sample),
                "original_worker_committed_tiles": self.original_worker_committed_tiles,
                "returning_worker_committed_tiles": self.returning_worker_committed_tiles,
                "returning_worker_job_count": len(self.returning_worker_jobs),
                "returning_worker_first_commit": (
                    dict(self.returning_worker_first_commit) if self.returning_worker_first_commit else None
                ),
                "survivor_committed_tiles": dict(self.survivor_committed_tiles),
            }


@contextmanager
def _managed_worker(port, token, kernel):
    proc = None
    try:
        with run_worker(port, token, kernel) as session:
            proc = session[2]
            yield session
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
        if proc is not None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            if proc.stdin:
                proc.stdin.close()
            if proc.stdout:
                proc.stdout.close()


def _serve_session(port, token, kernel, *, ready, start, done, tracker, is_fault_target, is_reconnected):
    role = "fault-target" if is_fault_target else "survivor"
    with _managed_worker(port, token, kernel) as (wid, ws, process, send, receive):
        if is_reconnected:
            tracker.record_reconnect(wid)
        if ready is not None:
            ready.set()
            if not start.wait(10):
                raise TimeoutError("Job did not start")
        while not done.is_set():
            if process.poll() is not None:
                raise RuntimeError(f"Node worker {wid} exited unexpectedly with code {process.returncode}")
            send("worker.ready", worker_id=wid, free_slots=1)
            assignment = receive()
            batched = isinstance(assignment, list)
            if not batched and assignment["type"] == "worker.idle":
                done.wait(0.01)
                continue
            tasks = assignment if batched else [assignment]
            if is_fault_target and not is_reconnected and tracker.try_trigger(wid, tasks):
                ws.close()
                tracker.mark_disconnected()
                return True
            results = []
            for item in tasks:
                task = item["payload"]
                if not is_fault_target or is_reconnected:
                    tracker.record_assignment(wid, task, is_reconnected=is_reconnected)
                payload = compute(process, {**task["input"], "kernel": task["kernel"]})
                payload.update({key: task[key] for key in ("job_id", "task_id", "attempt_id")})
                results.append({"v": 1, "type": "task.result", "payload": payload})
            ws.send(json.dumps(results if batched else results[0]))
            acknowledgement = receive()
            acks = acknowledgement if batched else [acknowledgement]
            if len(acks) != len(tasks) or any(ack["payload"]["status"] != "committed" for ack in acks):
                raise RuntimeError("Coordinator failed to commit results")
            for item in tasks:
                tracker.record_commit(wid, item["payload"], role=role, is_reconnected=is_reconnected)
    return False


def fault_work(port, token, ready, start, done, kernel, tracker, is_fault_target):
    disconnected = _serve_session(
        port, token, kernel,
        ready=ready, start=start, done=done, tracker=tracker,
        is_fault_target=is_fault_target, is_reconnected=False,
    )
    if not disconnected or done.is_set():
        return
    tracker.reassigned.wait(timeout=15.0)
    remaining = (tracker.disconnected_at + tracker.reconnect_delay_seconds) - time.monotonic()
    if remaining > 0 and done.wait(remaining):
        return
    if done.is_set():
        return
    _serve_session(
        port, token, kernel,
        ready=None, start=None, done=done, tracker=tracker,
        is_fault_target=True, is_reconnected=True,
    )


def _inspect_database(database, rows, fault_summary=None):
    uri = Path(database).resolve().as_uri()
    with closing(sqlite3.connect(f"{uri}?mode=ro", uri=True)) as db:
        status_counts = dict(db.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall())
        tile_stats = db.execute(
            """SELECT COUNT(*),
                      COALESCE(SUM(CASE WHEN result IS NULL THEN 1 ELSE 0 END), 0),
                      COALESCE(SUM(CASE WHEN attempts > 1 THEN 1 ELSE 0 END), 0),
                      COALESCE(SUM(attempts - 1), 0),
                      COALESCE(MAX(attempts), 0)
               FROM tiles"""
        ).fetchone()
        per_job = {
            job_id: (count, distinct_count, committed)
            for job_id, count, distinct_count, committed in db.execute(
                """SELECT job_id, COUNT(*), COUNT(DISTINCT tile_id),
                          COALESCE(SUM(CASE WHEN result IS NOT NULL THEN 1 ELSE 0 END), 0)
                   FROM tiles GROUP BY job_id"""
            ).fetchall()
        }
        results_count = db.execute("SELECT COUNT(*) FROM job_results").fetchone()[0]
        if results_count != len(rows):
            raise RuntimeError(f"Expected {len(rows)} archived job results in SQLite, found {results_count}")
        for row in rows:
            expected_tiles = (row["size"] // 64) ** 2
            stats = per_job.get(row["job_id"])
            if stats != (expected_tiles, expected_tiles, expected_tiles):
                raise RuntimeError(f"Unexpected SQLite tile counts for job {row['job_id']}: {stats}")
        if fault_summary is not None:
            for item in fault_summary["interrupted_tiles"]:
                tile_rows = db.execute(
                    "SELECT COUNT(*), COALESCE(MAX(attempts), 0), "
                    "COALESCE(SUM(CASE WHEN result IS NOT NULL THEN 1 ELSE 0 END), 0), "
                    "COALESCE(MAX(length(result)), 0) "
                    "FROM tiles WHERE job_id=? AND tile_id=?",
                    (item["job_id"], item["tile_id"]),
                ).fetchone()
                row_count, attempts, committed, result_bytes = tile_rows
                item["sqlite_row_count"] = row_count
                item["sqlite_attempts"] = attempts
                item["sqlite_committed"] = committed
                item["sqlite_result_bytes"] = result_bytes
                if row_count != 1 or committed != 1 or attempts < 2 or result_bytes != 64 * 64 * 2:
                    raise RuntimeError(f"Interrupted tile SQLite check failed: {item}")
    return {
        "job_status_counts": status_counts,
        "results_stored": results_count,
        "tiles_total": tile_stats[0],
        "tiles_uncommitted": tile_stats[1],
        "retried_tiles": tile_stats[2],
        "total_retry_attempts": tile_stats[3],
        "max_tile_attempts": tile_stats[4],
    }


def _verify_fault_recovery(fault_summary):
    if not fault_summary["triggered"] or not fault_summary["disconnected"]:
        raise RuntimeError("Planned worker disconnect did not trigger before the run finished")
    if not fault_summary["reconnected"]:
        raise RuntimeError("Faulted worker did not reconnect")
    if not fault_summary["returning_worker_contributed"]:
        raise RuntimeError("Reconnected worker did not commit any tiles")
    if not fault_summary["interrupted_tiles"]:
        raise RuntimeError("No interrupted tiles were recorded")
    for item in fault_summary["interrupted_tiles"]:
        if not item["replacement_attempt_id"] or item["replacement_attempt_id"] == item["old_attempt_id"]:
            raise RuntimeError(f"Missing distinct replacement attempt for interrupted tile: {item}")
        if not item["replacement_committed"]:
            raise RuntimeError(f"Replacement attempt did not commit for interrupted tile: {item}")


def run(args, database, rows, extra_report=None):
    start_workers, stop_workers = Event(), Event()
    tracker = (
        FaultTracker(
            target_size=args.size,
            fault_after_seconds=args.fault_after_seconds,
            reconnect_delay_seconds=args.reconnect_delay_seconds,
        )
        if args.disconnect_worker else None
    )
    db_samples = []
    with coordinator(database, args.workers) as (port, host_token, join_code):
        client = SwarmClient(host_token, f"http://127.0.0.1:{port}")
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            ready = [Event() for _ in range(args.workers)]
            if tracker is not None:
                futures = [
                    pool.submit(
                        fault_work, port, join_code, event, start_workers, stop_workers,
                        KERNEL, tracker, index == 0,
                    )
                    for index, event in enumerate(ready)
                ]
            else:
                futures = [
                    pool.submit(work, port, join_code, event, start_workers, stop_workers, KERNEL)
                    for event in ready
                ]

            def check_workers():
                for future in futures:
                    if future.done():
                        future.result()
                        raise RuntimeError("Benchmark worker stopped early")

            pending = deque()
            submitted = 0
            peak_queue = 0
            failed_jobs = 0
            next_sample = 60.0
            try:
                for event in ready:
                    if not event.wait(8):
                        check_workers()
                        raise TimeoutError("Benchmark worker did not connect")
                started = time.monotonic()
                if tracker is not None:
                    tracker.arm(started)
                    db_bytes, wal_bytes = _stat_db(database)
                    db_samples.append(dict(
                        elapsed_seconds=0.0, verified_jobs=0, pending_client_jobs=0,
                        coordinator_queue_depth=0, peak_queue=0,
                        database_bytes=db_bytes, wal_bytes=wal_bytes,
                    ))
                end = started + args.seconds
                while pending or submitted < args.jobs or time.monotonic() < end:
                    check_workers()
                    while len(pending) < args.depth and (submitted < args.jobs or time.monotonic() < end):
                        size = 64 if submitted % 4 == 0 else args.size
                        iterations = 64 if size == 64 else SAMPLES[size]
                        sent = time.monotonic()
                        job = client.submit(KERNEL, size=size, iterations=iterations, scheduling=args.mode)
                        pending.append((job, size, iterations, sent))
                        peak_queue = max(peak_queue, job["queue_position"])
                        submitted += 1
                    if not pending:
                        break
                    start_workers.set()
                    job, size, iterations, sent = pending.popleft()
                    state = job.wait(timeout=120, interval=0.25)
                    if state["job"]["status"] != "completed":
                        failed_jobs += 1
                        raise RuntimeError(f"Job {job.job_id} ended as {state['job']['status']}")
                    digest = hashlib.sha256(job.result()).hexdigest()
                    reference = MONTE_CARLO_REFERENCES[size, iterations]
                    if digest != reference or state["report"]["sha256"] != reference:
                        raise RuntimeError(f"Reference mismatch for job {job.job_id}")
                    queue_wait = (
                        datetime.fromisoformat(state["job"]["activated_at"])
                        - datetime.fromisoformat(state["job"]["created_at"])
                    ).total_seconds()
                    rows.append(dict(job_id=job.job_id, size=size, sha256=digest,
                                     queue_seconds=queue_wait,
                                     elapsed_seconds=state["elapsed_seconds"],
                                     submit_to_download_seconds=time.monotonic() - sent,
                                     workers=state["workers"]))
                    if args.seconds >= 120:
                        if len(rows) % 50 == 0:
                            elapsed_now = time.monotonic() - started
                            print(f"{len(rows)} verified jobs ({elapsed_now:.1f}s elapsed)", flush=True)
                    else:
                        print(f"{len(rows)} verified jobs", flush=True)
                    if tracker is not None:
                        elapsed_now = time.monotonic() - started
                        if elapsed_now >= next_sample:
                            db_bytes, wal_bytes = _stat_db(database)
                            health_now = client.health()
                            db_samples.append(dict(
                                elapsed_seconds=round(elapsed_now, 3),
                                verified_jobs=len(rows),
                                pending_client_jobs=len(pending),
                                coordinator_queue_depth=health_now["queue_depth"],
                                peak_queue=peak_queue,
                                database_bytes=db_bytes,
                                wal_bytes=wal_bytes,
                            ))
                            next_sample += 60.0
                health = client.health()
                if health["queue_depth"] or health["active_job_id"] is not None:
                    raise RuntimeError("Coordinator queue did not drain")
                check_workers()
                elapsed = time.monotonic() - started
                stop_workers.set()
                for future in futures:
                    future.result()
                db_bytes, wal_bytes = _stat_db(database)
                result = dict(
                    elapsed_seconds=elapsed,
                    peak_queue=peak_queue,
                    database_bytes=db_bytes,
                    wal_bytes=wal_bytes,
                )
                if tracker is not None:
                    db_samples.append(dict(
                        elapsed_seconds=round(elapsed, 3),
                        verified_jobs=len(rows),
                        pending_client_jobs=0,
                        coordinator_queue_depth=health["queue_depth"],
                        peak_queue=peak_queue,
                        database_bytes=db_bytes,
                        wal_bytes=wal_bytes,
                    ))
                    fault_summary = tracker.snapshot()
                    _verify_fault_recovery(fault_summary)
                    db_summary = _inspect_database(database, rows, fault_summary)
                    result.update(
                        jobs_submitted=submitted,
                        jobs_completed=len(rows),
                        jobs_failed=failed_jobs,
                        retries=db_summary,
                        database_samples=db_samples,
                        fault_recovery=fault_summary,
                        unexpected_worker_exits=0,
                    )
                    if extra_report is not None:
                        extra_report.update(
                            database_samples=db_samples,
                            fault_recovery=fault_summary,
                            retries=db_summary,
                            jobs_submitted=submitted,
                            jobs_completed=len(rows),
                            jobs_failed=failed_jobs,
                        )
                return result
            finally:
                if extra_report is not None and tracker is not None and "retries" not in extra_report:
                    extra_report["database_samples"] = db_samples
                    extra_report["fault_recovery"] = tracker.snapshot()
                    extra_report["jobs_submitted"] = submitted
                    extra_report["jobs_completed"] = len(rows)
                    extra_report["jobs_failed"] = failed_jobs
                stop_workers.set()
                start_workers.set()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--mode", choices=MODES, default="adaptive")
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=2)
    parser.add_argument("--size", type=int, choices=SAMPLES, default=256)
    parser.add_argument("--depth", type=int, default=4, help="Maximum outstanding jobs including the active job")
    parser.add_argument("--jobs", type=int, default=12, help="Minimum jobs to submit")
    parser.add_argument("--seconds", type=int, default=0, help="Minimum submission window before draining")
    parser.add_argument("--disconnect-worker", action="store_true",
                        help="Disconnect worker 0 mid-tile and reconnect after verifying survivor recovery")
    parser.add_argument("--fault-after-seconds", type=float, default=60.0,
                        help="Delay after start before triggering --disconnect-worker (0–300 s)")
    parser.add_argument("--reconnect-delay-seconds", type=float, default=2.0,
                        help="Minimum outage duration before reconnecting the faulted worker (0–60 s)")
    args = parser.parse_args()
    if not 2 <= args.depth <= 16 or not 1 <= args.jobs <= 10000 or not 0 <= args.seconds <= 3600:
        parser.error("Set depth to 2–16, jobs to 1–10000, and seconds to 0–3600")
    if args.disconnect_worker:
        if args.workers < 2:
            parser.error("--disconnect-worker requires at least 2 workers")
        if not 0.0 <= args.fault_after_seconds <= 300.0 or not 0.0 <= args.reconnect_delay_seconds <= 60.0:
            parser.error("Set fault-after-seconds to 0–300 and reconnect-delay-seconds to 0–60")

    rows = []
    with args.output.open("x", encoding="utf-8") as output:
        report = dict(mode=args.mode, worker_count=args.workers, depth=args.depth, jobs=rows)
        try:
            extra = {} if args.disconnect_worker else None
            with TemporaryDirectory(prefix="swarm-queue-") as directory:
                report.update(run(args, Path(directory) / "queue.sqlite3", rows, extra_report=extra))
            for field in ("queue_seconds", "elapsed_seconds", "submit_to_download_seconds"):
                values = [row[field] for row in rows]
                report[f"median_{field}"] = median(values)
                report[f"max_{field}"] = max(values)
        except BaseException as error:
            if args.disconnect_worker and extra:
                report.update(extra)
            report["failure"] = str(error)
            raise
        finally:
            json.dump(report, output, indent=2)


if __name__ == "__main__":
    main()
