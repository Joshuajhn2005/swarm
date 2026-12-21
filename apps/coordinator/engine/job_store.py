"""SQLite storage for resumable SWARM jobs, queued workloads, results, and API tokens."""

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import json
import sqlite3
import struct
from threading import local
from time import perf_counter

from apps.coordinator.engine.security import parse_iso_utc


class DuplicateSubmission(Exception):
    """A job already owns this principal's idempotency key."""


class JobStore:
    def __init__(self, path):
        self.path = Path(path)
        self._tile_writer = local()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    kernel TEXT NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    iterations INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    scheduling TEXT NOT NULL,
                    backend_policy TEXT NOT NULL DEFAULT 'auto',
                    priority INTEGER NOT NULL DEFAULT 50,
                    owner TEXT NOT NULL DEFAULT 'host',
                    deadline_ms INTEGER,
                    input_json TEXT,
                    verification_status TEXT NOT NULL DEFAULT 'unverified',
                    verification_mode TEXT NOT NULL DEFAULT 'none',
                    spot_checked_tiles INTEGER NOT NULL DEFAULT 0,
                    spot_check_failures INTEGER NOT NULL DEFAULT 0,
                    activated_at TEXT,
                    deadline_at TEXT,
                    expires_at TEXT,
                    pruned_at TEXT,
                    idempotency_key TEXT,
                    submission_fingerprint TEXT
                );
                CREATE TABLE IF NOT EXISTS tiles (
                    job_id TEXT NOT NULL REFERENCES jobs(id),
                    tile_id TEXT NOT NULL,
                    attempts INTEGER NOT NULL,
                    result BLOB,
                    PRIMARY KEY (job_id, tile_id)
                );
                CREATE TABLE IF NOT EXISTS reports (
                    job_id TEXT PRIMARY KEY REFERENCES jobs(id),
                    snapshot TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS job_results (
                    job_id TEXT PRIMARY KEY REFERENCES jobs(id),
                    content_type TEXT NOT NULL,
                    encoding TEXT NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    channels INTEGER NOT NULL DEFAULT 1,
                    sha256 TEXT NOT NULL,
                    data BLOB NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT,
                    verification_status TEXT NOT NULL DEFAULT 'unverified'
                );
                CREATE TABLE IF NOT EXISTS api_tokens (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE,
                    scopes TEXT NOT NULL,
                    rate_limit_per_min INTEGER NOT NULL DEFAULT 120,
                    created_at TEXT NOT NULL,
                    expires_at TEXT,
                    revoked_at TEXT,
                    last_used_at TEXT
                );
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    job_id TEXT,
                    worker_id TEXT,
                    participant_id TEXT,
                    detail TEXT
                );
            """)
            columns = {column[1] for column in db.execute("PRAGMA table_info(jobs)")}
            migrations = {
                "backend_policy": "ALTER TABLE jobs ADD COLUMN backend_policy TEXT NOT NULL DEFAULT 'auto'",
                "priority": "ALTER TABLE jobs ADD COLUMN priority INTEGER NOT NULL DEFAULT 50",
                "owner": "ALTER TABLE jobs ADD COLUMN owner TEXT NOT NULL DEFAULT 'host'",
                "deadline_ms": "ALTER TABLE jobs ADD COLUMN deadline_ms INTEGER",
                "input_json": "ALTER TABLE jobs ADD COLUMN input_json TEXT",
                "verification_status": "ALTER TABLE jobs ADD COLUMN verification_status TEXT NOT NULL DEFAULT 'unverified'",
                "verification_mode": "ALTER TABLE jobs ADD COLUMN verification_mode TEXT NOT NULL DEFAULT 'none'",
                "spot_checked_tiles": "ALTER TABLE jobs ADD COLUMN spot_checked_tiles INTEGER NOT NULL DEFAULT 0",
                "spot_check_failures": "ALTER TABLE jobs ADD COLUMN spot_check_failures INTEGER NOT NULL DEFAULT 0",
                "activated_at": "ALTER TABLE jobs ADD COLUMN activated_at TEXT",
                "deadline_at": "ALTER TABLE jobs ADD COLUMN deadline_at TEXT",
                "expires_at": "ALTER TABLE jobs ADD COLUMN expires_at TEXT",
                "pruned_at": "ALTER TABLE jobs ADD COLUMN pruned_at TEXT",
                "idempotency_key": "ALTER TABLE jobs ADD COLUMN idempotency_key TEXT",
                "submission_fingerprint": "ALTER TABLE jobs ADD COLUMN submission_fingerprint TEXT",
            }
            for col, ddl in migrations.items():
                if col not in columns:
                    db.execute(ddl)
            result_columns = {column[1] for column in db.execute("PRAGMA table_info(job_results)")}
            if "verification_status" not in result_columns:
                db.execute("ALTER TABLE job_results ADD COLUMN verification_status TEXT NOT NULL DEFAULT 'unverified'")
            db.execute("""
                UPDATE job_results
                SET verification_status = (
                    SELECT jobs.verification_status FROM jobs WHERE jobs.id = job_results.job_id
                )
                WHERE verification_status = 'unverified'
                  AND EXISTS (
                      SELECT 1 FROM jobs
                      WHERE jobs.id = job_results.job_id
                        AND jobs.verification_status IS NOT NULL
                        AND jobs.verification_status != 'unverified'
                  )
            """)
            db.executescript("""
                CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
                CREATE INDEX IF NOT EXISTS idx_jobs_owner ON jobs(owner);
                CREATE INDEX IF NOT EXISTS idx_jobs_expires_at ON jobs(expires_at);
                CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_owner_idempotency
                    ON jobs(owner, idempotency_key) WHERE idempotency_key IS NOT NULL;
                CREATE INDEX IF NOT EXISTS idx_job_results_expires_at ON job_results(expires_at);
                CREATE INDEX IF NOT EXISTS idx_audit_events_ts ON audit_events(ts);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15.0)
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def keep_tile_connection(self):
        """Reuse the coordinator thread's connection for claims and tile writes."""
        with self.connect() as db:
            self._tile_writer.connection = db
            try:
                yield
            finally:
                del self._tile_writer.connection

    @contextmanager
    def _tile_transaction(self):
        db = getattr(self._tile_writer, "connection", None)
        if db is None:
            with self.connect() as db:
                yield db
        else:
            # Each operation still commits or rolls back before returning.
            with db:
                yield db

    def create(self, job, scheduling, *, idempotency_key=None, submission_fingerprint=None):
        input_json = json.dumps(job.extra_input, allow_nan=False) if getattr(job, "extra_input", None) else None
        with self.connect() as db:
            inserted = db.execute(
                """INSERT INTO jobs
                (id,kernel,width,height,iterations,created_at,status,error,scheduling,
                 backend_policy,priority,owner,deadline_ms,input_json,verification_status,
                 verification_mode,activated_at,deadline_at,idempotency_key,submission_fingerprint)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner, idempotency_key) WHERE idempotency_key IS NOT NULL DO NOTHING""",
                (
                    job.job_id,
                    job.kernel,
                    job.width,
                    job.height,
                    job.max_iterations,
                    job.created_at,
                    job.status,
                    scheduling,
                    job.backend_policy,
                    getattr(job, "priority", 50),
                    getattr(job, "owner", "host"),
                    getattr(job, "deadline_ms", None),
                    input_json,
                    getattr(job, "verification_status", "unverified"),
                    job.verification_mode,
                    getattr(job, "activated_at", None),
                    getattr(job, "deadline_at", None),
                    idempotency_key,
                    submission_fingerprint,
                ),
            )
            if inserted.rowcount != 1:
                raise DuplicateSubmission

    def get_submission(self, owner: str, idempotency_key: str) -> dict | None:
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                """SELECT id AS job_id, kernel, status, submission_fingerprint
                FROM jobs WHERE owner=? AND idempotency_key=?""",
                (owner, idempotency_key),
            ).fetchone()
        return dict(row) if row is not None else None

    def set_activation(self, job_id: str, activated_at: str, deadline_at: str | None) -> None:
        with self.connect() as db:
            db.execute(
                "UPDATE jobs SET activated_at=?, deadline_at=? WHERE id=?",
                (activated_at, deadline_at, job_id),
            )

    def set_status(self, job_id: str, status: str, error: str | None = None, verification_status: str | None = None):
        with self.connect() as db:
            if verification_status is not None:
                db.execute(
                    "UPDATE jobs SET status=?, error=?, verification_status=? WHERE id=?",
                    (status, error, verification_status, job_id),
                )
            else:
                db.execute(
                    "UPDATE jobs SET status=?, error=? WHERE id=?",
                    (status, error, job_id),
                )

    def claim(self, job_id, tile_ids):
        with self._tile_transaction() as db:
            db.executemany("""
                INSERT INTO tiles (job_id, tile_id, attempts) VALUES (?, ?, 1)
                ON CONFLICT (job_id, tile_id) DO UPDATE SET attempts=attempts+1
            """, [(job_id, tile_id) for tile_id in tile_ids])
            db.execute("UPDATE jobs SET status='running' WHERE id=? AND status='queued'", (job_id,))

    def commit(self, job_id, tile_id, values, complete, *, pack_format="<H", spot_checked=False) -> float:
        """Persist a tile and return SQLite elapsed milliseconds, excluding packing."""
        blob = bytes(values) if pack_format == "B" else struct.pack(f"<{len(values)}H", *values)
        started = perf_counter()
        with self._tile_transaction() as db:
            changed = db.execute(
                "UPDATE tiles SET result=? WHERE job_id=? AND tile_id=? AND result IS NULL",
                (blob, job_id, tile_id),
            ).rowcount
            if changed != 1:
                raise RuntimeError("Missing or already committed tile in storage")
            if spot_checked:
                db.execute("UPDATE jobs SET spot_checked_tiles=spot_checked_tiles+1 WHERE id=?", (job_id,))
            if complete:
                db.execute("UPDATE jobs SET status='completed' WHERE id=?", (job_id,))
        return (perf_counter() - started) * 1000

    def record_spot_check_failure(self, job_id: str) -> None:
        with self.connect() as db:
            db.execute(
                "UPDATE jobs SET spot_check_failures=spot_check_failures+1, "
                "verification_status='verification_failed' WHERE id=?",
                (job_id,),
            )

    def get_job_owner(self, job_id: str) -> str | None:
        with self.connect() as db:
            row = db.execute("SELECT owner FROM jobs WHERE id=?", (job_id,)).fetchone()
        return row[0] if row is not None else None

    def finish(self, job_id, status, error, verification_status: str | None = None):
        self.set_status(job_id, status, error, verification_status=verification_status)

    def save_result(
        self,
        *,
        job_id: str,
        content_type: str,
        encoding: str,
        width: int,
        height: int,
        channels: int,
        sha256: str,
        data: bytes,
        expires_at: str | None = None,
        verification_status: str = "unverified",
    ) -> None:
        created_at = datetime.now(timezone.utc).isoformat()
        with self.connect() as db:
            db.execute(
                """INSERT OR REPLACE INTO job_results
                (job_id, content_type, encoding, width, height, channels, sha256, data, created_at, expires_at, verification_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (job_id, content_type, encoding, width, height, channels, sha256, data, created_at, expires_at, verification_status),
            )

    def get_result(self, job_id: str) -> dict | None:
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                """SELECT job_results.*, jobs.verification_status AS job_verification_status
                FROM job_results
                LEFT JOIN jobs ON jobs.id=job_results.job_id AND jobs.status='completed'
                WHERE job_results.job_id=?""",
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        result = dict(row)
        job_verification_status = result.pop("job_verification_status")
        # Older wheels persisted the verification outcome only on the job.
        if result["verification_status"] == "unverified" and job_verification_status:
            result["verification_status"] = job_verification_status
        return result

    def set_job_expiry(self, job_id: str, expires_at: str | None) -> None:
        normalized = parse_iso_utc(expires_at).isoformat() if expires_at is not None else None
        with self.connect() as db:
            db.execute(
                "UPDATE jobs SET expires_at=? WHERE id=? AND status IN ('completed', 'failed', 'cancelled')",
                (normalized, job_id),
            )

    def prune_expired_data(self, now_iso: str | None = None) -> dict:
        """Delete heavy data for expired terminal jobs while keeping compact job metadata."""
        cutoff = parse_iso_utc(now_iso) if now_iso else datetime.now(timezone.utc)
        cutoff_iso = cutoff.isoformat()
        with self.connect() as db:
            candidates: set[str] = set()
            for job_id, exp in db.execute(
                "SELECT job_id, expires_at FROM job_results WHERE expires_at IS NOT NULL"
            ).fetchall():
                try:
                    if parse_iso_utc(exp) <= cutoff:
                        candidates.add(job_id)
                except ValueError:
                    continue
            for job_id, exp in db.execute(
                "SELECT id, expires_at FROM jobs "
                "WHERE status IN ('completed', 'failed', 'cancelled') "
                "AND pruned_at IS NULL AND expires_at IS NOT NULL"
            ).fetchall():
                try:
                    if parse_iso_utc(exp) <= cutoff:
                        candidates.add(job_id)
                except ValueError:
                    continue

            if not candidates:
                freelist = db.execute("PRAGMA freelist_count").fetchone()[0]
                return {
                    "pruned_job_ids": [],
                    "pruned_jobs": 0,
                    "deleted_results": 0,
                    "deleted_tiles": 0,
                    "deleted_reports": 0,
                    "cleared_inputs": 0,
                    "freelist_count": freelist,
                }

            # Double-guard status so active/queued jobs can never be pruned.
            placeholders = ",".join("?" for _ in candidates)
            terminal_ids = [
                row[0]
                for row in db.execute(
                    f"SELECT id FROM jobs WHERE id IN ({placeholders}) "
                    "AND status IN ('completed', 'failed', 'cancelled')",
                    tuple(candidates),
                ).fetchall()
            ]
            if not terminal_ids:
                freelist = db.execute("PRAGMA freelist_count").fetchone()[0]
                return {
                    "pruned_job_ids": [],
                    "pruned_jobs": 0,
                    "deleted_results": 0,
                    "deleted_tiles": 0,
                    "deleted_reports": 0,
                    "cleared_inputs": 0,
                    "freelist_count": freelist,
                }

            params = [(jid,) for jid in terminal_ids]
            deleted_results = db.executemany("DELETE FROM job_results WHERE job_id=?", params).rowcount
            deleted_tiles = db.executemany("DELETE FROM tiles WHERE job_id=?", params).rowcount
            deleted_reports = db.executemany("DELETE FROM reports WHERE job_id=?", params).rowcount
            cleared_inputs = db.executemany(
                "UPDATE jobs SET input_json=NULL WHERE id=? AND input_json IS NOT NULL",
                params,
            ).rowcount
            db.executemany(
                "UPDATE jobs SET pruned_at=? WHERE id=? AND pruned_at IS NULL",
                [(cutoff_iso, jid) for jid in terminal_ids],
            )
            freelist = db.execute("PRAGMA freelist_count").fetchone()[0]
            return {
                "pruned_job_ids": terminal_ids,
                "pruned_jobs": len(terminal_ids),
                "deleted_results": max(0, deleted_results),
                "deleted_tiles": max(0, deleted_tiles),
                "deleted_reports": max(0, deleted_reports),
                "cleared_inputs": max(0, cleared_inputs),
                "freelist_count": freelist,
            }

    def prune_expired_results(self, now_iso: str | None = None) -> int:
        return self.prune_expired_data(now_iso)["deleted_results"]

    def archive(self, snapshot):
        with self.connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO reports VALUES (?, ?)",
                (snapshot["job"]["job_id"], json.dumps(snapshot, allow_nan=False)),
            )

    def history(self, limit=100):
        with self.connect() as db:
            rows = db.execute(
                "SELECT snapshot FROM reports ORDER BY rowid DESC LIMIT ?", (limit,)
            )
            return [json.loads(row[0]) for row in rows]

    def get_report(self, job_id):
        with self.connect() as db:
            row = db.execute("SELECT snapshot FROM reports WHERE job_id=?", (job_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def get_terminal_job_metadata(self, job_id: str) -> dict | None:
        """Read terminal job metadata without loading job inputs, tiles, or report blobs."""
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                """
                SELECT id AS job_id, kernel, status, error, width, height,
                       backend_policy, scheduling, priority, owner, created_at,
                       activated_at, deadline_at, expires_at, pruned_at,
                       verification_status, spot_checked_tiles,
                       (SELECT COUNT(*) FROM tiles
                        WHERE tiles.job_id=jobs.id AND result IS NOT NULL) AS committed_tasks
                FROM jobs WHERE id=? AND status IN ('completed', 'failed', 'cancelled')
                """,
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["data_pruned"] = data.get("pruned_at") is not None
        return dict(data, paused=False, queue_position=None, recovered=True)

    def get_failed_or_cancelled_job(self, job_id: str) -> dict | None:
        """Read terminal status without loading job inputs or tile data."""
        meta = self.get_terminal_job_metadata(job_id)
        if meta is None or meta["status"] not in ("failed", "cancelled"):
            return None
        return meta

    def list_jobs(self, *, status: str | None = None, limit: int = 100) -> list[dict]:
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            if status:
                rows = db.execute(
                    "SELECT * FROM jobs WHERE status=? ORDER BY rowid DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM jobs ORDER BY rowid DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(row) for row in rows]

    def load_resumable(self):
        """Read resumable jobs in creation order, or the latest unpruned terminal job."""
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            target_rows = db.execute(
                "SELECT * FROM jobs WHERE status IN ('running', 'queued') ORDER BY rowid ASC"
            ).fetchall()
            if not target_rows:
                target_rows = db.execute(
                    "SELECT * FROM jobs WHERE pruned_at IS NULL "
                    "AND (kernel != 'convolution.v1' OR input_json IS NOT NULL) "
                    "ORDER BY rowid DESC LIMIT 1"
                ).fetchall()
            results = []
            for job in target_rows:
                tiles = db.execute("SELECT * FROM tiles WHERE job_id=?", (job["id"],)).fetchall()
                results.append((job, tiles))
            return results

    def latest(self):
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            job = db.execute("SELECT * FROM jobs ORDER BY rowid DESC LIMIT 1").fetchone()
            if job is None:
                return None
            rows = db.execute("SELECT * FROM tiles WHERE job_id=?", (job["id"],)).fetchall()
        return job, rows

    def save_api_token(self, *, token_id: str, name: str, token_hash: str, scopes: list[str],
                       rate_limit_per_min: int, created_at: str, expires_at: str | None) -> None:
        with self.connect() as db:
            db.execute(
                """INSERT INTO api_tokens
                (id, name, token_hash, scopes, rate_limit_per_min, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (token_id, name, token_hash, json.dumps(scopes), rate_limit_per_min, created_at, expires_at),
            )

    def find_api_token(self, token_hash: str) -> dict | None:
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM api_tokens WHERE token_hash=?", (token_hash,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["scopes"] = json.loads(data["scopes"])
        return data

    def touch_api_token(self, token_id: str, ts: str) -> None:
        with self.connect() as db:
            db.execute("UPDATE api_tokens SET last_used_at=? WHERE id=?", (ts, token_id))

    def list_api_tokens(self) -> list[dict]:
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT id, name, scopes, rate_limit_per_min, created_at, expires_at, revoked_at, last_used_at FROM api_tokens ORDER BY rowid DESC").fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["scopes"] = json.loads(item["scopes"])
            out.append(item)
        return out

    def revoke_api_token(self, token_id: str, ts: str) -> bool:
        with self.connect() as db:
            cur = db.execute(
                "UPDATE api_tokens SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
                (ts, token_id),
            )
            return cur.rowcount == 1

    def record_event(self, *, ts: str, event_type: str, job_id: str | None = None,
                     worker_id: str | None = None, participant_id: str | None = None,
                     detail: str | None = None) -> None:
        with self.connect() as db:
            db.execute(
                """INSERT INTO audit_events (ts, event_type, job_id, worker_id, participant_id, detail)
                VALUES (?, ?, ?, ?, ?, ?)""",
                (ts, event_type, job_id, worker_id, participant_id, detail),
            )
