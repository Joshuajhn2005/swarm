import asyncio
import base64
from collections import deque
from contextlib import asynccontextmanager, nullcontext
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
from ipaddress import IPv4Address, IPv4Network
import json
import logging
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import struct
import time
from typing import Literal
from uuid import uuid4
import weakref

from fastapi import (
    FastAPI,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from jsonschema import Draft202012Validator, ValidationError
from pydantic import BaseModel, ConfigDict, Field
from starlette.websockets import WebSocketState
from websockets.exceptions import WebSocketException

from apps.coordinator.engine.job_store import DuplicateSubmission, JobStore
from apps.coordinator.engine.observability import (
    EventRingBuffer,
    build_diagnostics,
    database_health,
)
from apps.coordinator.engine.protocol import (
    BinaryProtocolError,
    decode_result_frame,
)
from apps.coordinator.engine.resources import ResourceManager
from apps.coordinator.engine.security import (
    SlidingWindowRateLimiter,
    TokenManager,
)
from apps.coordinator.engine.service import (
    CONVOLUTION,
    EngineService,
    GPU_KERNELS,
    KERNEL,
    KERNELS,
    MONTE_CARLO,
    ResultTiming,
    TERMINAL,
)
from apps.coordinator.engine.verification import (
    CONVOLUTION_PRESETS,
    sha256_bytes,
    sha256_uint16,
    should_spot_check,
)
from benchmarks.batch_scheduler import BatchScheduler
from benchmarks.lan_report import LanReport
from benchmarks.lan_validation import LanMessageValidator
from benchmarks.remote import bridge_url, invite


# --------------------------------------------------
# APPLICATION CONFIGURATION
# --------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]
API_VERSION = "1.0.0"
WORKER_LOSS_GRACE_SECONDS = 60.0
MAINTENANCE_INTERVAL_SECONDS = 0.25
PRUNE_INTERVAL_SECONDS = 60.0
COMPLETED_RESULTS_MAX_BYTES = 128 * 1024 * 1024


def _terminal_expiry_iso() -> str | None:
    if RESULT_TTL_SECONDS <= 0:
        return None
    return (datetime.now(timezone.utc) + timedelta(seconds=RESULT_TTL_SECONDS)).isoformat()


async def _prune_expired_storage() -> dict | None:
    current_engine = engine
    if current_engine.store is None:
        return None
    summary = await asyncio.to_thread(current_engine.store.prune_expired_data)
    if current_engine is not engine:
        return summary
    active_id = current_engine.active_job_id()
    for jid in summary["pruned_job_ids"]:
        completed_results.pop(jid, None)
        job = current_engine._jobs.get(jid)
        if jid != active_id and job is not None and job.status in TERMINAL:
            current_engine._jobs.pop(jid, None)
    return summary


async def _maintenance_loop():
    last_prune = time.monotonic()
    while True:
        await asyncio.sleep(MAINTENANCE_INTERVAL_SECONDS)
        try:
            sync_coordinator_state()
            now = time.monotonic()
            if engine.store is not None and now - last_prune >= PRUNE_INTERVAL_SECONDS:
                last_prune = now
                summary = await _prune_expired_storage()
                if summary and summary["pruned_jobs"]:
                    event_log.emit(
                        "storage.results_pruned",
                        pruned_jobs=summary["pruned_jobs"],
                        deleted_results=summary["deleted_results"],
                        deleted_tiles=summary["deleted_tiles"],
                        deleted_reports=summary["deleted_reports"],
                        cleared_inputs=summary["cleared_inputs"],
                        freelist_count=summary["freelist_count"],
                    )
        except Exception:
            logging.exception("Coordinator maintenance tick failed")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _maintenance_task, remote_task
    with engine.store.keep_tile_connection() if engine.store is not None else nullcontext():
        sync_coordinator_state()
        _maintenance_task = asyncio.create_task(_maintenance_loop())
        try:
            yield
        finally:
            task = _maintenance_task
            _maintenance_task = None
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            rt = remote_task
            remote_task = None
            if rt is not None and not rt.done():
                rt.cancel()
                await asyncio.gather(rt, return_exceptions=True)
            for ws in list(worker_sockets.values()):
                try:
                    if ws.application_state is WebSocketState.CONNECTED:
                        await ws.close(code=1001, reason="Coordinator shutting down")
                except Exception:
                    pass
            if engine.store is not None:
                try:
                    with engine.store.connect() as db:
                        db.execute("PRAGMA wal_checkpoint(PASSIVE)")
                except sqlite3.Error:
                    logging.exception("SQLite WAL checkpoint failed during shutdown")


app = FastAPI(title="SWARM Multi-Device Computing", version=API_VERSION, lifespan=lifespan)

database = os.environ.get("SWARM_DB")
engine = EngineService(lease_ms=30000, store=JobStore(database) if database else None)

JOIN_TOKEN = secrets.token_hex(4)
JOIN_VERSION = uuid4().hex
JOIN_EXPIRES = time.monotonic() + 900
MAX_WORKERS = int(os.environ.get("SWARM_MAX_WORKERS", "4") or "4")
MAX_QUEUE_DEPTH = max(1, int(os.environ.get("SWARM_MAX_QUEUE_DEPTH", "64") or "64"))
RESULT_TTL_SECONDS = max(0, int(os.environ.get("SWARM_RESULT_TTL_SECONDS", "86400") or "86400"))
HOST_TOKEN = secrets.token_hex(16)
launch_ticket = None

JOB_ID = None

benchmark_started_at = None
benchmark_elapsed = None
COORDINATOR_STARTED_AT = time.monotonic()

active_connections = set()
report = LanReport()
scheduler = BatchScheduler("single")
worker_kernels = {}
worker_sockets = {}
recent_reports = deque(maxlen=100)
completed_results: dict[str, dict] = {}
remote_task = None
remote_deadline = 0
remote_lock = asyncio.Lock()
_grace_job_id: str | None = None
_grace_started_mono: float | None = None
_finalized_by_engine: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_maintenance_task: asyncio.Task | None = None

resources = ResourceManager(max_workers_per_participant=MAX_WORKERS)
rate_limiter = SlidingWindowRateLimiter()
event_log = EventRingBuffer(
    secrets_provider=lambda: (HOST_TOKEN, JOIN_TOKEN, os.getenv("SWARM_RELAY_KEY", ""))
)


class _DynamicTokenManager(TokenManager):
    def __init__(self):
        super().__init__(store=None)

    @property
    def _active_store(self):
        return engine.store

    def create_token(self, name: str, **kwargs):
        self._store = self._active_store
        return super().create_token(name, **kwargs)

    def check_token(self, raw_token: str, required_scope: str | None = None):
        self._store = self._active_store
        return super().check_token(raw_token, required_scope)

    def authenticate(self, raw_token: str, required_scope: str | None = None):
        self._store = self._active_store
        return super().authenticate(raw_token, required_scope)

    def list_tokens(self):
        self._store = self._active_store
        return super().list_tokens()

    def revoke_token(self, token_id: str):
        self._store = self._active_store
        return super().revoke_token(token_id)


token_manager = _DynamicTokenManager()


def _job_result_payload(job_id: str) -> tuple[bytes, dict]:
    job = engine.get_job(job_id)
    raw = engine.get_result_bytes(job_id)
    if job["kernel"] == CONVOLUTION:
        digest = sha256_bytes(raw)
        content_type = "application/octet-stream"
        encoding = "uint8"
    else:
        pixels = engine.get_image(job_id)
        digest = sha256_uint16(pixels)
        content_type = "application/octet-stream"
        encoding = "uint16-le"
    meta = {
        "job_id": job_id,
        "kernel": job["kernel"],
        "width": job["width"],
        "height": job["height"],
        "channels": job.get("channels", 1),
        "sha256": digest,
        "content_type": content_type,
        "encoding": encoding,
        "verification_status": job.get("verification_status", "unverified"),
    }
    return raw, meta


def record_image():
    if JOB_ID is None:
        return []
    job = engine.get_job(JOB_ID)
    if job["kernel"] == CONVOLUTION:
        raw = engine.get_result_bytes(JOB_ID)
        report.digest = sha256_bytes(raw)
        return list(raw)
    pixels = engine.get_image(JOB_ID)
    report.digest = hashlib.sha256(struct.pack(f"<{len(pixels)}H", *pixels)).hexdigest()
    if report.kernel == MONTE_CARLO:
        _, samples = report.settings
        report.pi_estimate = 4 * sum(pixels) / (len(pixels) * samples)
    return pixels


def _save_terminal_result(job_id: str) -> None:
    job = engine.get_job(job_id)
    if job["status"] != "completed":
        return
    try:
        raw, meta = _job_result_payload(job_id)
    except (KeyError, ValueError):
        return
    completed_results[job_id] = {"data": raw, **meta}
    while len(completed_results) > 64 or sum(len(v["data"]) for v in completed_results.values()) > COMPLETED_RESULTS_MAX_BYTES:
        oldest = next(iter(completed_results))
        if oldest == job_id:
            break
        completed_results.pop(oldest, None)
    if engine.store is not None:
        expires_at = _terminal_expiry_iso()
        try:
            engine.store.save_result(
                job_id=job_id,
                content_type=meta["content_type"],
                encoding=meta["encoding"],
                width=meta["width"],
                height=meta["height"],
                channels=meta["channels"],
                sha256=meta["sha256"],
                data=raw,
                expires_at=expires_at,
                verification_status=meta["verification_status"],
            )
        except sqlite3.Error:
            logging.exception("Could not persist SWARM job result")
    engine.evict_terminal_jobs(max_retained=64, exclude={JOB_ID} if JOB_ID else ())


def _configure_report_for_job(job_snapshot: dict, *, keep_scheduler: BatchScheduler | None = None):
    global report, scheduler, benchmark_started_at, benchmark_elapsed
    fresh_report = LanReport()
    active_peer_labels = {
        report.workers[wid]["peer"]
        for wid in active_connections
        if wid in report.workers and report.workers[wid].get("peer")
    }
    fresh_report.peers = {
        ip: label for ip, label in report.peers.items() if label in active_peer_labels
    }
    for wid, row in list(report.workers.items()):
        if wid in active_connections:
            fresh_report.register(
                wid,
                None,
                False,
                None,
                peer=row["peer"],
                participant_id=row.get("participant_id", wid),
                backend=row.get("preferred_backend"),
            )
    for wid in active_connections:
        if wid in engine._workers:
            engine._workers[wid].completed_tasks = 0
            engine._workers[wid].throughput = None
    report = fresh_report
    width = job_snapshot.get("width", 512)
    height = job_snapshot.get("height", width)
    iterations = engine._jobs[job_snapshot["job_id"]].max_iterations
    report.settings = (width, iterations)
    report.width = width
    report.height = height
    report.channels = job_snapshot.get("channels", 1)
    report.total_tiles = job_snapshot.get("total_tasks", 0)
    report.scheduling = job_snapshot.get("scheduling", "single")
    report.initial_workers = active_connections.copy()
    report.kernel = job_snapshot["kernel"]
    report.backend_policy = job_snapshot.get("backend_policy", "auto")
    report.spot_checked_tiles = job_snapshot["spot_checked_tiles"]
    report.spot_check_failures = job_snapshot.get("spot_check_failures", 0)
    if job_snapshot["recovered"]:
        report.pixels = engine.committed_pixels(job_snapshot["job_id"])
        report.restored_pixels = report.pixels
    if keep_scheduler is not None:
        scheduler = keep_scheduler
    else:
        scheduler = BatchScheduler(report.scheduling)
    benchmark_started_at = time.monotonic()
    benchmark_elapsed = None


def _finalized_set() -> set[str]:
    return _finalized_by_engine.setdefault(engine, set())


def _reset_grace_timer() -> None:
    global _grace_job_id, _grace_started_mono
    _grace_job_id = None
    _grace_started_mono = None


def _compatible_worker_ids(kernel: str, policy: str) -> list[str]:
    return [
        wid for wid in active_connections
        if supports_backend(wid, kernel, policy)
    ]


def _grace_remaining_seconds(now: float | None = None) -> float | None:
    if _grace_job_id is None or _grace_started_mono is None or _grace_job_id != JOB_ID:
        return None
    ts = time.monotonic() if now is None else float(now)
    return max(0.0, WORKER_LOSS_GRACE_SECONDS - (ts - _grace_started_mono))


def _finalize_job_once(finished_job_id: str) -> None:
    global benchmark_elapsed
    done = _finalized_set()
    if finished_job_id in done or finished_job_id not in engine._jobs:
        return
    snapshot = engine.get_job(finished_job_id)
    if snapshot["status"] not in TERMINAL:
        return
    done.add(finished_job_id)

    if snapshot["status"] == "completed" and finished_job_id == JOB_ID and report.digest is None:
        if benchmark_started_at is not None:
            benchmark_elapsed = time.monotonic() - benchmark_started_at
        pixels = record_image()
        if snapshot["recovered"]:
            benchmark_elapsed = None
        snap_report = report.snapshot(benchmark_elapsed)
        if snap_report:
            engine._jobs[finished_job_id].verification_status = snap_report["verification_status"]
            if engine.store is not None:
                engine.store.finish(
                    finished_job_id,
                    "completed",
                    None,
                    verification_status=snap_report["verification_status"],
                )
        archive_result()
        _save_terminal_result(finished_job_id)
        event_log.emit(
            "job.completed",
            job_id=finished_job_id,
            kernel=snapshot["kernel"],
            sha256=report.digest,
            verification=snap_report["verification_status"] if snap_report else None,
            elapsed_s=round(benchmark_elapsed, 4) if benchmark_elapsed else None,
        )
        _print_completion_summary(pixels)
    elif snapshot["status"] == "completed":
        _save_terminal_result(finished_job_id)
        event_log.emit(
            "job.completed",
            job_id=finished_job_id,
            kernel=snapshot["kernel"],
        )
    else:
        event_log.emit(
            f"job.{snapshot['status']}",
            level="WARNING" if snapshot["status"] == "failed" else "INFO",
            job_id=finished_job_id,
            error=snapshot.get("error"),
        )
    if engine.store is not None and snapshot["status"] in TERMINAL:
        try:
            engine.store.set_job_expiry(finished_job_id, _terminal_expiry_iso())
        except sqlite3.Error:
            logging.exception("Could not set SWARM job expiry")


def _promote_to_job(next_id: str, now: float) -> None:
    global JOB_ID
    JOB_ID = next_id
    next_snap = engine.get_job(next_id)
    prev_scheduler = scheduler
    next_scheduler = BatchScheduler(next_snap.get("scheduling", "adaptive"))
    if next_scheduler.mode == "adaptive" and prev_scheduler.mode == "adaptive":
        next_scheduler.seed_from(prev_scheduler, active_connections, now)
    _reset_grace_timer()
    _configure_report_for_job(next_snap, keep_scheduler=next_scheduler)
    event_log.emit("job.promoted", job_id=next_id, kernel=next_snap["kernel"])


def sync_coordinator_state(now: float | None = None) -> None:
    """Enforce leases, deadlines, and worker-loss grace; keep JOB_ID/report/scheduler in sync."""
    global _grace_job_id, _grace_started_mono
    ts = time.monotonic() if now is None else float(now)

    if _grace_job_id is not None and _grace_job_id not in engine._jobs:
        _reset_grace_timer()

    max_steps = len(engine._jobs) + 2
    for _ in range(max_steps):
        expired = engine.tick(ts)
        for exp in expired:
            resources.record_failure(exp.worker_id, "expired")
            w_rec = resources.workers.get(exp.worker_id)
            if w_rec is not None:
                scheduler.set_reliability(exp.worker_id, w_rec.reliability_score, w_rec.quarantined)

        if JOB_ID is not None and JOB_ID in engine._jobs:
            if engine.get_job(JOB_ID)["status"] in TERMINAL:
                _reset_grace_timer()
                _finalize_job_once(JOB_ID)

        active_id = engine.active_job_id()
        if active_id is not None and active_id != JOB_ID:
            _promote_to_job(active_id, ts)
            continue

        if active_id is None:
            _reset_grace_timer()
            break

        active_snap = engine.get_job(active_id)
        if active_snap["paused"]:
            _reset_grace_timer()
            break

        if _compatible_worker_ids(active_snap["kernel"], active_snap["backend_policy"]):
            if _grace_job_id == active_id and _grace_started_mono is not None:
                event_log.emit("job.workers_recovered", job_id=active_id)
            _reset_grace_timer()
            break

        if _grace_job_id != active_id or _grace_started_mono is None:
            _grace_job_id = active_id
            _grace_started_mono = ts
            event_log.emit(
                "job.waiting_for_workers",
                level="WARNING",
                job_id=active_id,
                kernel=active_snap["kernel"],
                backend_policy=active_snap["backend_policy"],
                grace_seconds=WORKER_LOSS_GRACE_SECONDS,
            )
            break

        if (ts - _grace_started_mono) >= WORKER_LOSS_GRACE_SECONDS:
            reason = (
                "no compatible WebGPU workers available within grace period"
                if active_snap["backend_policy"] == "webgpu"
                else "no compatible workers available within grace period"
            )
            _reset_grace_timer()
            engine.fail_job(active_id, reason, ts)
            _finalize_job_once(active_id)
            next_id = engine.active_job_id()
            if next_id is not None and next_id != active_id:
                _promote_to_job(next_id, ts)
                continue
        break


def _print_completion_summary(pixels):
    print("\n")
    print("=" * 50)
    print("SWARM COMPUTATION COMPLETE")
    print("=" * 50)
    print(f"Elements received: {len(pixels)}")
    if benchmark_elapsed is not None and benchmark_elapsed > 0:
        print(f"End-to-end execution time: {benchmark_elapsed:.3f} seconds")
        throughput = len(pixels) / benchmark_elapsed
        print(f"Combined throughput: {throughput:.2f} elements/sec")
    print(f"SHA-256: {report.digest}")
    print("\nLOGICAL WORKER CONTRIBUTIONS")
    for device in engine.list_workers():
        print(f"Worker: {device['worker_id'][:8]}")
        print(f"Completed tasks: {device['completed_tasks']}")
        print(f"Worker throughput (smoothed): {(device['throughput_pixels_per_s'] or 0.0):.2f} pixels/sec")
        print("-" * 40)
    print("=" * 50)
    print()


restored_jobs = engine.restore_all()
if restored_jobs:
    for restored_snap in restored_jobs:
        if restored_snap["status"] in TERMINAL and restored_snap["job_id"] != engine.active_job_id():
            _finalized_set().add(restored_snap["job_id"])
    JOB_ID = engine.active_job_id() or restored_jobs[-1]["job_id"]
    restored_job = engine.get_job(JOB_ID)
    _configure_report_for_job(restored_job)
    if restored_job["status"] == "completed":
        record_image()
        if engine.store is None or engine.store.get_result(JOB_ID) is None:
            _save_terminal_result(JOB_ID)
        _finalized_set().add(JOB_ID)
    elif restored_job["status"] in TERMINAL:
        _finalized_set().add(JOB_ID)

TASK_IDS = ("job_id", "task_id", "attempt_id")


def task_key(payload):
    return tuple(payload[field] for field in TASK_IDS)


# --------------------------------------------------
# PROTOCOL VALIDATION
# --------------------------------------------------

schema = json.loads(
    (ROOT / "packages/protocol/worker-message.schema.json")
    .read_text(encoding="utf-8")
)
v2_schema = json.loads(
    (ROOT / "packages/protocol/worker-message-v2.schema.json")
    .read_text(encoding="utf-8")
)

validator = LanMessageValidator(schema)
v2_validator = Draft202012Validator(v2_schema)


# --------------------------------------------------
# STARTUP INFORMATION
# --------------------------------------------------

print("\nSWARM MULTI-DEVICE COMPUTING")
print("----------------------------------------")
print(f"Join code: {JOIN_TOKEN}")
print(f"Host control token: {HOST_TOKEN}")
print("----------------------------------------")
print("Waiting for computational workers...")
print("Computation has not started.\n")


# --------------------------------------------------
# MESSAGE GENERATOR
# --------------------------------------------------

def message(kind, **payload):
    return {
        "v": 1,
        "type": kind,
        "payload": payload,
    }


# --------------------------------------------------
# HEALTH & WORKER INTERFACE
# --------------------------------------------------

@app.get("/healthz")
async def healthz():
    db = database_health(engine.store, include_counts=False)
    return {
        "status": "ok" if db["ok"] else "degraded",
        "version": API_VERSION,
        "uptime_seconds": round(max(0.0, time.monotonic() - COORDINATOR_STARTED_AT), 2),
    }


@app.get("/readyz")
async def readyz():
    db = database_health(engine.store, include_counts=False)
    if not db["ok"]:
        raise HTTPException(status_code=503, detail="Database unavailable")
    return {
        "status": "ready",
        "database": db["status"],
        "connected_workers": len(active_connections),
    }


@app.get("/")
async def worker_page():
    return FileResponse(ROOT / "benchmarks/lan_worker.html", headers={
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "frame-ancestors 'none'; base-uri 'none'; object-src 'none'",
    })


@app.get("/worker-capacity")
async def worker_capacity():
    return {"available": max(0, MAX_WORKERS - len(active_connections))}


# --------------------------------------------------
# HOST & API AUTHORIZATION
# --------------------------------------------------

def is_local(connection):
    server = connection.scope.get("server")
    return bool(
        connection.client and server
        and connection.client.host in ("127.0.0.1", "::1", server[0])
    )


def authorize_host(request: Request):
    token = request.headers.get("x-host-token", "")

    if not is_local(request):
        raise HTTPException(
            status_code=403,
            detail="Host control is local only",
        )

    if not secrets.compare_digest(
        token.encode("utf-8"),
        HOST_TOKEN.encode("ascii"),
    ):
        raise HTTPException(
            status_code=403,
            detail="Invalid host token",
        )


def _extract_api_credential(request: Request) -> str:
    host_header = request.headers.get("x-host-token", "")
    if host_header:
        return host_header
    api_key = request.headers.get("x-api-key", "")
    if api_key:
        return api_key
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def authorize_api(request: Request, scope: str) -> str:
    """Authenticate local host token or scoped API key and enforce rate limits."""
    if not is_local(request):
        raise HTTPException(status_code=403, detail="API access is local only")

    credential = _extract_api_credential(request)
    if not credential:
        raise HTTPException(status_code=403, detail="Invalid host token")

    if secrets.compare_digest(credential.encode("utf-8"), HOST_TOKEN.encode("ascii")):
        allowed, retry_after = rate_limiter.allow("host", 600)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="Rate limit exceeded",
                headers={"Retry-After": str(retry_after)},
            )
        return "host"

    token_info = token_manager.authenticate(credential, required_scope=scope)
    if token_info is None:
        raise HTTPException(status_code=403, detail="Invalid or insufficient API token")

    allowed, retry_after = rate_limiter.allow(f"tok:{token_info.token_id}", token_info.rate_limit_per_min)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="API token rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )
    return f"tok:{token_info.token_id}"


def _recheck_api_credential(credential: str, scope: str) -> bool:
    if not credential:
        return False
    if secrets.compare_digest(credential.encode("utf-8"), HOST_TOKEN.encode("ascii")):
        return True
    return token_manager.check_token(credential, required_scope=scope) is not None


def _lookup_job_owner(job_id: str) -> str | None:
    if job_id in engine._jobs:
        return engine._jobs[job_id].owner
    if engine.store is not None:
        return engine.store.get_job_owner(job_id)
    saved = next((run for run in recent_reports if run["job"]["job_id"] == job_id), None)
    return saved["job"].get("owner") if saved is not None else None


def _can_access_job(principal: str, job_owner: str | None) -> bool:
    if principal == "host":
        return True
    return job_owner is not None and job_owner == principal


# --------------------------------------------------
# START COMPUTATION & HOST CONSOLE
# --------------------------------------------------

@app.get("/host")
async def host_page(request: Request):
    if not is_local(request):
        raise HTTPException(status_code=403, detail="Host console is local only")
    return FileResponse(ROOT / "apps/host-web/index.html", headers={
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "frame-ancestors 'none'; base-uri 'none'",
    })


def issue_launch_url(port):
    """Called only by the local launcher after binding the coordinator port."""
    global launch_ticket
    code = secrets.token_urlsafe(32)
    origin = "http://127.0.0.1" + (f":{port}" if port != 80 else "")
    launch_ticket = (origin, time.monotonic() + 60, code)
    return f"{origin}/host#launch={code}"


@app.post("/benchmark/launch")
async def redeem_launch(request: Request):
    global launch_ticket
    ticket = launch_ticket
    if ticket and time.monotonic() >= ticket[1]:
        launch_ticket = ticket = None
    if (
        not ticket or not request.client or request.client.host != "127.0.0.1"
        or request.headers.get("origin") != ticket[0]
        or "http://" + request.headers.get("host", "") != ticket[0]
        or not secrets.compare_digest(
            request.headers.get("x-launch-code", "").encode(),
            ticket[2].encode(),
        )
    ):
        raise HTTPException(403, "Launch link unavailable")
    launch_ticket = None
    return Response(HOST_TOKEN, media_type="text/plain", headers={"Cache-Control": "no-store"})


LAN_NETWORKS = tuple(IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def lan_address(value):
    ip = IPv4Address(value)
    if not any(ip in network for network in LAN_NETWORKS):
        raise ValueError("Expected a private LAN address")
    return ip


def local_addresses():
    try:
        addresses = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        return []
    candidates = set()
    for *_, endpoint in addresses:
        try:
            ip = lan_address(endpoint[0])
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as check:
                check.bind((str(ip), 0))
            candidates.add(ip)
        except (ValueError, OSError):
            continue
    return [str(ip) for ip in sorted(candidates)]


@app.get("/benchmark/addresses")
async def address_options(request: Request):
    authorize_host(request)
    return {"addresses": await asyncio.to_thread(local_addresses)}


@app.post("/benchmark/session")
async def pairing(request: Request, response: Response, address: str, rotate: bool = False):
    global JOIN_TOKEN, JOIN_EXPIRES, JOIN_VERSION
    authorize_host(request)
    try:
        ip = lan_address(address)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Enter the laptop's private IPv4 address") from exc
    if rotate or time.monotonic() >= JOIN_EXPIRES:
        JOIN_TOKEN = secrets.token_hex(4)
        JOIN_VERSION = uuid4().hex
        JOIN_EXPIRES = time.monotonic() + 900
    port = request.url.port or 80
    url = f"http://{ip}:{port}/#join={JOIN_TOKEN}"
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return {"url": url, "version": JOIN_VERSION, "expires_in": max(0, int(JOIN_EXPIRES - time.monotonic()))}


@app.post("/benchmark/qr")
async def pairing_qr(request: Request, response: Response, address: str, version: str | None = None):
    details = await pairing(request, response, address)
    if version is not None and version != JOIN_VERSION:
        raise HTTPException(409, "Join code changed. Generate a fresh QR.")
    try:
        import qrcode
        from qrcode.image.svg import SvgPathImage
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="QR dependency is unavailable. Use the pairing link.") from exc
    svg = BytesIO_cls = __import__("io").BytesIO()
    qrcode.make(details["url"], image_factory=SvgPathImage).save(BytesIO_cls)
    return Response(
        BytesIO_cls.getvalue(),
        media_type="image/svg+xml",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'",
        },
    )


@app.get("/benchmark/image")
async def benchmark_image(request: Request):
    authorize_host(request)
    if (
        JOB_ID is None or JOB_ID not in engine._jobs or report.kernel != KERNEL
        or engine.get_job(JOB_ID)["status"] != "completed"
    ):
        raise HTTPException(status_code=409, detail="No completed fractal")
    size, limit = report.settings
    pixels = bytes(0 if value == limit else (value * 37) % 256 for value in engine.get_image(JOB_ID))
    return Response(
        pixels,
        media_type="application/octet-stream",
        headers={"X-Image-Size": str(size), "Cache-Control": "no-store"},
    )


def supports_backend(worker_id, kernel, policy):
    if worker_id in resources.workers and resources.workers[worker_id].quarantined:
        return False
    if worker_id in engine._workers:
        worker = engine._workers[worker_id]
        if not worker.connected or kernel not in worker.kernels:
            return False
    if kernel not in worker_kernels.get(worker_id, {KERNEL}):
        return False
    declared = report.workers.get(worker_id, {}).get("preferred_backend")
    return (
        policy == "auto"
        or policy == "cpu" and declared in {"cpu", "webgpu", None}
        or policy == "webgpu" and kernel in GPU_KERNELS and declared == "webgpu"
    )


@app.post("/benchmark/start")
async def start_benchmark(
    request: Request,
    size: int = 1024,
    iterations: int = 4096,
    expected_workers: int = 1,
    scheduling: str = "single",
    next_run: bool = False,
    kernel: str = KERNEL,
    backend_policy: Literal["auto", "cpu", "webgpu"] = "auto",
):
    global JOB_ID, benchmark_started_at, benchmark_elapsed
    global scheduler, report, engine

    authorize_host(request)
    sync_coordinator_state()

    if JOB_ID is not None and (
        not next_run or engine.get_job(JOB_ID)["status"] not in TERMINAL
    ):
        raise HTTPException(
            status_code=409,
            detail="A terminal job and next_run=true are required for another job",
        )

    if kernel not in {KERNEL, MONTE_CARLO}:
        raise HTTPException(status_code=400, detail="Unknown workload")

    if not 64 <= size <= 1024:
        raise HTTPException(status_code=400, detail="Invalid image size")

    if not 1 <= iterations <= 4096:
        raise HTTPException(status_code=400, detail="Invalid iteration count")

    if not 0 <= expected_workers <= MAX_WORKERS:
        raise HTTPException(status_code=400, detail="Invalid worker count")

    if scheduling not in {"single", "fixed", "adaptive"}:
        raise HTTPException(status_code=400, detail="Invalid scheduling mode")

    if expected_workers and len(active_connections) != expected_workers:
        raise HTTPException(
            status_code=409,
            detail=f"Expected {expected_workers} connected workers. Found {len(active_connections)}.",
        )
    if backend_policy == "webgpu" and kernel not in GPU_KERNELS:
        raise HTTPException(400, "This workload has no WebGPU implementation.")
    compatible = [wid for wid in active_connections if supports_backend(wid, kernel, backend_policy)]
    if not expected_workers and not compatible:
        raise HTTPException(409, "Join at least one worker that supports this workload and backend policy.")
    if expected_workers and len(compatible) != expected_workers:
        raise HTTPException(409, "A connected worker does not support this workload.")

    next_scheduler = BatchScheduler(scheduling)
    if (
        JOB_ID is not None and scheduling == report.scheduling == "adaptive"
        and report.settings == (size, iterations) and report.kernel == kernel
        and report.backend_policy == backend_policy
        and not report.was_paused and not engine.get_job(JOB_ID)["recovered"]
        and engine.get_job(JOB_ID)["status"] == "completed"
    ):
        next_scheduler.seed_from(scheduler, active_connections, time.monotonic())

    if JOB_ID is not None:
        fresh_report = LanReport()
        fresh_report.peers = report.peers.copy()
        fresh_engine = EngineService(lease_ms=30000, store=engine.store)
        for worker_id in report.workers:
            if worker_id in active_connections:
                fresh_engine.on_worker_join(worker_id, list(worker_kernels.get(worker_id, {KERNEL})), 1)
                fresh_report.register(
                    worker_id,
                    None,
                    False,
                    None,
                    peer=report.workers[worker_id]["peer"],
                    participant_id=report.workers[worker_id].get("participant_id", worker_id),
                    backend=report.workers[worker_id].get("preferred_backend"),
                )
        engine = fresh_engine
        report = fresh_report
        _reset_grace_timer()

    benchmark_started_at = time.monotonic()
    benchmark_elapsed = None

    job = engine.create_job(
        {
            "kernel": kernel,
            "image_width": size,
            "image_height": size,
            "max_iterations": iterations,
        },
        scheduling=scheduling,
        backend_policy=backend_policy,
    )

    JOB_ID = job["job_id"]
    report.settings = (size, iterations)
    report.width = size
    report.height = size
    report.channels = 1
    report.total_tiles = job["total_tasks"]
    report.scheduling = scheduling
    report.initial_workers = active_connections.copy()
    report.kernel = kernel
    report.backend_policy = backend_policy
    scheduler = next_scheduler
    event_log.emit("job.started", job_id=JOB_ID, kernel=kernel, scheduling=scheduling, backend_policy=backend_policy)

    print("\nBENCHMARK STARTED")
    print("----------------------------------------")
    print(f"Job ID: {JOB_ID}")
    print(f"Workers: {len(active_connections)}")
    print(f"Resolution: {size} x {size}")
    print(f"Iterations: {iterations}")
    print("----------------------------------------\n")

    return job


# --------------------------------------------------
# BENCHMARK STATUS & REMOTE INVITATIONS
# --------------------------------------------------

def remote_configuration():
    origin = os.getenv("SWARM_RELAY_ORIGIN", "")
    key = os.getenv("SWARM_RELAY_KEY", "")
    if not origin or not key:
        return "Remote sharing is disabled. Configure a trusted relay first."
    try:
        endpoint = bridge_url(origin)
    except ValueError:
        return "Check the relay origin. Use HTTPS without a path or trailing slash."
    if endpoint.startswith("wss:") and (len(key) != 64 or any(c not in "0123456789abcdef" for c in key)):
        return "The HTTPS relay needs a 64-character lowercase hexadecimal key."
    if len(key) < 32 or not key.isascii() or not key.isprintable():
        return "Check the relay key format on the coordinator."
    return None


@app.post("/benchmark/remote")
async def remote_invitation(request: Request, response: Response, revoke: bool = False):
    global remote_task, remote_deadline
    authorize_host(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    async with remote_lock:
        if remote_task and not remote_task.done():
            if not revoke:
                raise HTTPException(409, "Disconnect the existing remote invitation first.")
            remote_task.cancel()
            await asyncio.gather(remote_task, return_exceptions=True)
        if revoke:
            event_log.emit("remote.revoked")
            return {"revoked": True}
        origin = os.getenv("SWARM_RELAY_ORIGIN", "")
        key = os.getenv("SWARM_RELAY_KEY", "")
        issue = remote_configuration()
        if issue:
            raise HTTPException(503, issue)
        try:
            url, remote_task = await invite(origin, key, serve_worker)
        except (WebSocketException, ValueError, OSError, TimeoutError) as exc:
            raise HTTPException(503, "Cannot reach the configured relay.") from exc
        remote_deadline = time.monotonic() + 900
        event_log.emit("remote.invited")
        return {"url": url}


@app.get("/benchmark/status")
async def benchmark_status(request: Request):
    authorize_host(request)
    sync_coordinator_state()
    return {
        **current_snapshot(),
        "remote_issue": remote_configuration(),
        "pairing_version": JOIN_VERSION,
        "pairing_seconds": max(0, int(JOIN_EXPIRES - time.monotonic())),
    }


def current_snapshot():
    active = bool(remote_task and not remote_task.done())
    joined = any(report.workers.get(wid, {}).get("peer") == "internet-1" for wid in active_connections)
    grace_remaining = _grace_remaining_seconds()
    return {
        "remote_available": remote_configuration() is None,
        "remote_active": active,
        "remote_join_seconds": max(0, int(remote_deadline - time.monotonic())) if active and not joined else None,
        "connected_workers": len(active_connections),
        "compatible_workers": sum(
            supports_backend(wid, report.kernel, report.backend_policy) for wid in active_connections
        ) if JOB_ID is not None else None,
        "worker_loss_grace_seconds": round(grace_remaining, 1) if grace_remaining is not None else None,
        "queue_depth": engine.queue_depth(),
        "job": (
            engine.get_job(JOB_ID)
            if JOB_ID is not None and JOB_ID in engine._jobs
            else None
        ),
        "elapsed_seconds": benchmark_elapsed,
        "report": report.snapshot(benchmark_elapsed),
        "workers": [
            {
                **worker,
                **report.workers[worker["worker_id"]],
                "kernels": sorted(worker_kernels.get(worker["worker_id"], ())),
                **(
                    {"reliability_score": round(resources.workers[worker["worker_id"]].reliability_score, 3),
                     "capabilities": dict(resources.workers[worker["worker_id"]].capabilities)}
                    if worker["worker_id"] in resources.workers else {}
                ),
            }
            for worker in engine.list_workers()
            if worker["worker_id"] in report.workers
        ],
    }


def archive_result():
    snapshot = current_snapshot()
    if engine.store is None:
        recent_reports.appendleft(deepcopy(snapshot))
        return
    try:
        engine.store.archive(snapshot)
    except sqlite3.Error:
        logging.exception("Could not archive completed SWARM report")
        report.archive_failed = True


@app.get("/benchmark/history")
async def benchmark_history(request: Request):
    authorize_host(request)
    store = engine.store
    runs = store.history() if store else list(recent_reports)
    return {"persistent": store is not None, "runs": runs}


@app.post("/benchmark/control/{action}")
async def control_benchmark(request: Request, action: str):
    authorize_host(request)
    if JOB_ID is None:
        raise HTTPException(status_code=409, detail="No job")
    return await _apply_job_control(JOB_ID, action)


async def _apply_job_control(target_job_id: str, action: str) -> dict:
    sync_coordinator_state()
    if target_job_id not in engine._jobs:
        raise HTTPException(status_code=404, detail="Job not found")
    if action == "cancel":
        job = engine.get_job(target_job_id)
        if job["status"] in TERMINAL:
            return job
        was_active = target_job_id == JOB_ID and target_job_id == engine.active_job_id()
        cancelled = engine.cancel_job(target_job_id)
        if was_active:
            # Close worker sockets only when cancelling the actively executing job
            # if no queued job immediately replaces it (preserves M1 cancel semantics).
            if engine.active_job_id() is None:
                sync_coordinator_state()
                for sock in list(worker_sockets.values()):
                    try:
                        await sock.close(code=1000, reason="Job cancelled")
                    except (RuntimeError, WebSocketDisconnect, OSError):
                        pass
            else:
                sync_coordinator_state()
        else:
            _finalize_job_once(target_job_id)
        return cancelled
    if action in {"pause", "resume"}:
        try:
            updated = engine.set_paused(target_job_id, action == "pause")
            if action == "pause" and target_job_id == JOB_ID:
                report.was_paused = True
                _reset_grace_timer()
            event_log.emit(f"job.{action}d", job_id=target_job_id)
            if action == "resume":
                sync_coordinator_state()
                if target_job_id in engine._jobs:
                    updated = engine.get_job(target_job_id)
            return updated
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    raise HTTPException(status_code=404, detail="Unknown action")


# --------------------------------------------------
# COMMERCIAL DEVELOPER API v1
# --------------------------------------------------

class JobSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kernel: Literal["mandelbrot.v1", "monte-carlo.v1", "convolution.v1"]
    size: int = Field(default=512, ge=64, le=1024)
    iterations: int = Field(default=1024, ge=1, le=4096)
    input: dict | None = None
    scheduling: Literal["single", "fixed", "adaptive"] = "adaptive"
    backend_policy: Literal["auto", "cpu", "webgpu"] = "auto"
    priority: int = Field(default=50, ge=0, le=100)
    deadline_ms: int | None = Field(default=None, ge=1000, le=86_400_000)
    verify: Literal["none", "spot_check"] = "none"


class TokenCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=80)
    scopes: list[Literal["jobs:read", "jobs:write", "resources:read"]] = Field(
        default=["jobs:read", "jobs:write", "resources:read"]
    )
    rate_limit_per_min: int = Field(default=120, ge=1, le=10000)
    expires_at: str | None = None


@app.get("/api/v1/health")
async def api_health(request: Request):
    authorize_api(request, "resources:read")
    sync_coordinator_state()
    return {
        "status": "ok",
        "version": API_VERSION,
        "database": database_health(engine.store),
        "queue_depth": engine.queue_depth(),
        "active_job_id": engine.active_job_id(),
        "connected_workers": len(active_connections),
    }


@app.get("/api/v1/resources")
async def api_resources(request: Request):
    authorize_api(request, "resources:read")
    sync_coordinator_state()
    pool = resources.summary()
    # Include legacy workers joined via fixtures without full resources registration.
    known = {w["worker_id"] for w in pool["workers"]}
    for wid in active_connections:
        if wid not in known:
            row = report.workers.get(wid, {})
            pool["workers"].append({
                "worker_id": wid,
                "participant_id": row.get("participant_id", wid),
                "peer": row.get("peer", "unknown"),
                "kernels": sorted(worker_kernels.get(wid, ())),
                "preferred_backend": row.get("preferred_backend"),
                "capabilities": {},
                "protocol_caps": [],
                "reliability_score": 1.0,
                "quarantined": False,
                "committed_tasks": 0,
                "committed_pixels": 0,
                "spot_check_passes": 0,
                "spot_check_failures": 0,
                "profiles": {},
            })
            pool["connected_workers"] += 1
            pool["healthy_workers"] += 1
            for k in worker_kernels.get(wid, ()):
                if k not in pool["supported_kernels"]:
                    pool["supported_kernels"].append(k)
            pool["supported_kernels"].sort()
    pool["max_workers"] = MAX_WORKERS
    pool["available_slots"] = max(0, MAX_WORKERS - len(active_connections))
    pool["active_job_id"] = engine.active_job_id()
    pool["queue_depth"] = engine.queue_depth()
    return pool


@app.get("/api/v1/kernels")
async def api_kernels(request: Request):
    authorize_api(request, "resources:read")
    return {
        "kernels": [
            {
                "id": "mandelbrot.v1",
                "title": "Mandelbrot Set Tile Renderer",
                "backends": ["cpu"],
                "deterministic": True,
                "output_encoding": "uint16-le",
                "parameters": {
                    "image_width": {"type": "integer", "min": 1, "max": 2048},
                    "image_height": {"type": "integer", "min": 1, "max": 2048},
                    "max_iterations": {"type": "integer", "min": 1, "max": 4096},
                },
            },
            {
                "id": "monte-carlo.v1",
                "title": "Deterministic Monte Carlo Pi Estimation",
                "backends": ["cpu", "webgpu"],
                "deterministic": True,
                "output_encoding": "uint16-le",
                "parameters": {
                    "image_width": {"type": "integer", "min": 1, "max": 2048},
                    "image_height": {"type": "integer", "min": 1, "max": 2048},
                    "max_iterations": {"type": "integer", "min": 1, "max": 4096, "meaning": "samples per cell"},
                },
            },
            {
                "id": "convolution.v1",
                "title": "Tiled 2D Image Convolution & Filtering",
                "backends": ["cpu", "webgpu"],
                "deterministic": True,
                "output_encoding": "uint8",
                "presets": sorted(CONVOLUTION_PRESETS),
                "parameters": {
                    "image_width": {"type": "integer", "min": 1, "max": 2048},
                    "image_height": {"type": "integer", "min": 1, "max": 2048},
                    "channels": {"enum": [1, 4]},
                    "preset": {"enum": sorted(CONVOLUTION_PRESETS)},
                    "kernel_size": {"enum": [3, 5]},
                    "weights": {"type": "array[int]", "range": [-1024, 1024]},
                    "divisor": {"type": "integer", "min": 1, "max": 65536},
                    "bias": {"type": "integer", "min": -1024, "max": 1024},
                    "pixels_b64": {"type": "base64(uint8)"},
                },
            },
        ]
    }


def _replay_submission(owner: str, key: str, fingerprint: str) -> JSONResponse | None:
    existing = engine.store.get_submission(owner, key)
    if existing is None:
        return None
    if existing.pop("submission_fingerprint") != fingerprint:
        raise HTTPException(409, "Idempotency-Key was already used for different job settings.")
    job_id = existing["job_id"]
    if job_id in engine._jobs:
        existing = engine.get_job(job_id)
    else:
        existing = engine.store.get_terminal_job_metadata(job_id) or existing
    return JSONResponse(existing, headers={"Idempotency-Replayed": "true"})


@app.post("/api/v1/jobs", status_code=201)
async def submit_job(request: Request, submission: JobSubmission):
    return _submit_job(request, submission)


@app.post("/api/v1/jobs/idempotent", status_code=201)
async def submit_idempotent_job(request: Request, submission: JobSubmission):
    return _submit_job(request, submission, require_key=True)


def _submit_job(request: Request, submission: JobSubmission, *, require_key: bool = False):
    global JOB_ID, scheduler
    owner = authorize_api(request, "jobs:write")
    keys = request.headers.getlist("idempotency-key")
    if require_key and not keys:
        raise HTTPException(400, "Idempotency-Key is required for this endpoint.")
    sync_coordinator_state()

    if submission.input is not None:
        job_input = dict(submission.input)
        job_input["kernel"] = submission.kernel
    elif submission.kernel in (KERNEL, MONTE_CARLO):
        job_input = {
            "kernel": submission.kernel,
            "image_width": submission.size,
            "image_height": submission.size,
            "max_iterations": submission.iterations,
        }
    else:
        job_input = None

    key = fingerprint = None
    if keys:
        if len(keys) != 1 or re.fullmatch(r"[A-Za-z0-9._-]{1,128}", keys[0]) is None:
            raise HTTPException(400, "Idempotency-Key must be 1–128 letters, digits, dots, underscores, or hyphens.")
        if engine.store is None:
            raise HTTPException(409, "Idempotent submission requires SQLite persistence (SWARM_DB).")
        key = keys[0]
        settings = submission.model_dump(exclude={"size", "iterations", "input"})
        settings["input"] = job_input
        canonical = json.dumps(settings, sort_keys=True, separators=(",", ":")).encode("utf-8")
        fingerprint = hashlib.sha256(canonical).hexdigest()
        replay = _replay_submission(owner, key, fingerprint)
        if replay is not None:
            return replay

    if submission.backend_policy == "webgpu" and submission.kernel not in GPU_KERNELS:
        raise HTTPException(400, "This workload has no WebGPU implementation.")
    if not any(supports_backend(wid, submission.kernel, submission.backend_policy) for wid in active_connections):
        raise HTTPException(409, "Join at least one worker that supports this workload and backend policy.")
    if job_input is None:
        raise HTTPException(400, "convolution.v1 requires a structured input payload")

    current_active = engine.active_job_id() is not None
    if current_active and engine.queue_depth() >= MAX_QUEUE_DEPTH:
        raise HTTPException(429, f"Job queue is full (limit {MAX_QUEUE_DEPTH}). Try again later.")
    try:
        created = engine.create_job(
            job_input,
            scheduling=submission.scheduling,
            backend_policy=submission.backend_policy,
            allow_queue=True,
            priority=submission.priority,
            owner=owner,
            deadline_ms=submission.deadline_ms,
            verification_mode=submission.verify,
            idempotency_key=key,
            submission_fingerprint=fingerprint,
        )
    except DuplicateSubmission:
        return _replay_submission(owner, key, fingerprint)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    if not current_active:
        prev_scheduler = scheduler
        next_scheduler = BatchScheduler(submission.scheduling)
        if (
            JOB_ID is not None
            and submission.scheduling == report.scheduling == "adaptive"
            and report.kernel == submission.kernel
            and report.backend_policy == submission.backend_policy
            and not report.was_paused
            and JOB_ID in engine._jobs
            and not engine.get_job(JOB_ID)["recovered"]
            and engine.get_job(JOB_ID)["status"] == "completed"
        ):
            next_scheduler.seed_from(prev_scheduler, active_connections, time.monotonic())
        JOB_ID = created["job_id"]
        _reset_grace_timer()
        _configure_report_for_job(created, keep_scheduler=next_scheduler)
        event_log.emit(
            "job.started",
            job_id=JOB_ID,
            kernel=submission.kernel,
            owner=owner,
            priority=submission.priority,
            verify=submission.verify,
        )
    else:
        event_log.emit(
            "job.queued",
            job_id=created["job_id"],
            kernel=submission.kernel,
            owner=owner,
            priority=submission.priority,
            queue_position=created.get("queue_position"),
        )
    return created


@app.get("/api/v1/jobs")
async def list_api_jobs(request: Request, status: str | None = None, limit: int = 100):
    principal = authorize_api(request, "jobs:read")
    sync_coordinator_state()
    if not 1 <= limit <= 500:
        raise HTTPException(400, "limit must be 1..500")
    live = [j for j in engine.list_jobs(status=status) if _can_access_job(principal, j.get("owner"))]
    seen = {item["job_id"] for item in live}
    items = list(reversed(live))
    if engine.store is not None and len(items) < limit:
        for row in engine.store.list_jobs(status=status, limit=limit):
            if row["id"] in seen or not _can_access_job(principal, row["owner"]):
                continue
            items.append({
                "job_id": row["id"],
                "kernel": row["kernel"],
                "status": row["status"],
                "width": row["width"],
                "height": row["height"],
                "backend_policy": row["backend_policy"],
                "scheduling": row["scheduling"],
                "priority": row["priority"],
                "owner": row["owner"],
                "created_at": row["created_at"],
                "expires_at": row.get("expires_at"),
                "pruned_at": row.get("pruned_at"),
                "data_pruned": row.get("pruned_at") is not None,
                "error": row["error"],
                "verification_status": row["verification_status"],
            })
            if len(items) >= limit:
                break
    return {"jobs": items[:limit], "queue_depth": engine.queue_depth(), "active_job_id": engine.active_job_id()}


@app.get("/api/v1/jobs/{job_id}")
async def job_progress(request: Request, job_id: str):
    principal = authorize_api(request, "jobs:read")
    sync_coordinator_state()
    owner = _lookup_job_owner(job_id)
    if owner is None or not _can_access_job(principal, owner):
        raise HTTPException(404, "Job report not found")
    if job_id == JOB_ID and job_id in engine._jobs:
        if principal == "host":
            return current_snapshot()
        snap = engine.get_job(job_id) if job_id in engine._jobs else None
        return {
            "job": snap,
            "queue_depth": engine.queue_depth(),
            "report": report.snapshot(benchmark_elapsed),
            "elapsed_seconds": benchmark_elapsed,
            "workers": [],
        }
    snap = engine.get_job(job_id) if job_id in engine._jobs else None
    if snap is None or snap["status"] in TERMINAL:
        saved = (
            engine.store.get_report(job_id) if engine.store
            else next((run for run in recent_reports if run["job"]["job_id"] == job_id), None)
        )
        if saved is not None:
            if principal != "host":
                return {**saved, "workers": []}
            return saved
    if snap is None and engine.store is not None:
        snap = engine.store.get_terminal_job_metadata(job_id)
    if snap is None:
        raise HTTPException(404, "Job report not found")
    return {
        "job": snap,
        "queue_depth": engine.queue_depth(),
        "connected_workers": len(active_connections) if principal == "host" else None,
        "report": None,
        "workers": [],
    }


@app.post("/api/v1/jobs/{job_id}/cancel")
async def cancel_submitted_job(request: Request, job_id: str):
    principal = authorize_api(request, "jobs:write")
    sync_coordinator_state()
    owner = _lookup_job_owner(job_id)
    if owner is None or not _can_access_job(principal, owner):
        raise HTTPException(404, "The job is not current or active")
    if job_id == JOB_ID and job_id in engine._jobs:
        return await _apply_job_control(job_id, "cancel")
    if job_id in engine._jobs and engine.get_job(job_id)["status"] not in TERMINAL:
        return await _apply_job_control(job_id, "cancel")
    raise HTTPException(404, "The job is not current or active")


@app.post("/api/v1/jobs/{job_id}/pause")
async def pause_submitted_job(request: Request, job_id: str):
    principal = authorize_api(request, "jobs:write")
    sync_coordinator_state()
    owner = _lookup_job_owner(job_id)
    if owner is None or not _can_access_job(principal, owner):
        raise HTTPException(404, "The job is not active")
    if job_id != JOB_ID and (job_id not in engine._jobs or engine.get_job(job_id)["status"] in TERMINAL):
        raise HTTPException(404, "The job is not active")
    return await _apply_job_control(job_id, "pause")


@app.post("/api/v1/jobs/{job_id}/resume")
async def resume_submitted_job(request: Request, job_id: str):
    principal = authorize_api(request, "jobs:write")
    sync_coordinator_state()
    owner = _lookup_job_owner(job_id)
    if owner is None or not _can_access_job(principal, owner):
        raise HTTPException(404, "The job is not active")
    if job_id != JOB_ID and (job_id not in engine._jobs or engine.get_job(job_id)["status"] in TERMINAL):
        raise HTTPException(404, "The job is not active")
    return await _apply_job_control(job_id, "resume")


@app.get("/api/v1/jobs/{job_id}/result")
async def job_result(request: Request, job_id: str):
    principal = authorize_api(request, "jobs:read")
    sync_coordinator_state()
    owner = _lookup_job_owner(job_id)
    if owner is None or not _can_access_job(principal, owner):
        raise HTTPException(404, "Job result not found")
    if job_id in engine._jobs:
        snap = engine.get_job(job_id)
        if snap["status"] != "completed":
            raise HTTPException(409, "Job result is not ready")
        raw, meta = _job_result_payload(job_id)
        return Response(
            raw,
            media_type=meta["content_type"],
            headers={
                "X-Grid-Size": str(meta["width"]),
                "X-Grid-Width": str(meta["width"]),
                "X-Grid-Height": str(meta["height"]),
                "X-Channels": str(meta["channels"]),
                "X-Encoding": meta["encoding"],
                "X-SHA256": meta["sha256"],
                "X-Verification-Status": meta["verification_status"],
                "Cache-Control": "no-store",
            },
        )
    cached = completed_results.get(job_id)
    if cached is not None:
        return Response(
            cached["data"],
            media_type=cached["content_type"],
            headers={
                "X-Grid-Size": str(cached["width"]),
                "X-Grid-Width": str(cached["width"]),
                "X-Grid-Height": str(cached["height"]),
                "X-Channels": str(cached["channels"]),
                "X-Encoding": cached["encoding"],
                "X-SHA256": cached["sha256"],
                "X-Verification-Status": cached["verification_status"],
                "Cache-Control": "no-store",
            },
        )
    if engine.store is not None:
        stored = engine.store.get_result(job_id)
        if stored is not None:
            return Response(
                stored["data"],
                media_type=stored["content_type"],
                headers={
                    "X-Grid-Size": str(stored["width"]),
                    "X-Grid-Width": str(stored["width"]),
                    "X-Grid-Height": str(stored["height"]),
                    "X-Channels": str(stored["channels"]),
                    "X-Encoding": stored["encoding"],
                    "X-SHA256": stored["sha256"],
                    "X-Verification-Status": stored.get("verification_status", "unverified"),
                    "Cache-Control": "no-store",
                },
            )
        if engine.store.get_failed_or_cancelled_job(job_id) is not None:
            raise HTTPException(409, "Job result is not ready")
    raise HTTPException(404, "Job result not found")


@app.get("/api/v1/jobs/{job_id}/events")
async def job_events_stream(request: Request, job_id: str):
    principal = authorize_api(request, "jobs:read")
    credential = _extract_api_credential(request)
    owner = _lookup_job_owner(job_id)
    if owner is None or not _can_access_job(principal, owner):
        raise HTTPException(404, "Job not found")

    def snapshot():
        if job_id in engine._jobs:
            return engine.get_job(job_id)
        if engine.store is not None:
            saved = engine.store.get_report(job_id)
            if saved is not None:
                return saved["job"]
            return engine.store.get_terminal_job_metadata(job_id)
        return None

    if snapshot() is None:
        raise HTTPException(404, "Job not found")

    async def stream():
        last_sent = None
        last_write_at = time.monotonic()
        while True:
            if await request.is_disconnected():
                break
            if not _recheck_api_credential(credential, "jobs:read"):
                break
            sync_coordinator_state()
            snap = snapshot()
            if snap is None:
                break
            payload = (
                snap["status"],
                snap.get("committed_tasks"),
                snap.get("paused"),
                snap.get("queue_position"),
                snap.get("verification_status"),
                snap.get("spot_checked_tiles"),
                snap.get("error"),
            )
            if payload != last_sent:
                last_sent = payload
                last_write_at = time.monotonic()
                yield f"data: {json.dumps(snap)}\n\n"
            elif time.monotonic() - last_write_at >= 5.0:
                last_write_at = time.monotonic()
                yield ": keepalive\n\n"
            if snap["status"] in TERMINAL:
                break
            await asyncio.sleep(0.15)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})


@app.post("/api/v1/tokens", status_code=201)
async def create_api_token(request: Request, response: Response, body: TokenCreateRequest):
    authorize_host(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    try:
        raw_secret, info = token_manager.create_token(
            body.name,
            scopes=body.scopes,
            rate_limit_per_min=body.rate_limit_per_min,
            expires_at=body.expires_at,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    event_log.emit("auth.token_created", token_id=info.token_id, name=info.name, scopes=sorted(info.scopes))
    return {
        "token": raw_secret,
        "token_id": info.token_id,
        "name": info.name,
        "scopes": sorted(info.scopes),
        "rate_limit_per_min": info.rate_limit_per_min,
        "created_at": info.created_at,
        "expires_at": info.expires_at,
    }


@app.get("/api/v1/tokens")
async def list_api_tokens(request: Request, response: Response):
    authorize_host(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return {"tokens": token_manager.list_tokens()}


@app.delete("/api/v1/tokens/{token_id}")
async def revoke_api_token(request: Request, token_id: str):
    authorize_host(request)
    if not token_manager.revoke_token(token_id):
        raise HTTPException(404, "Token not found")
    event_log.emit("auth.token_revoked", token_id=token_id)
    return {"revoked": True, "token_id": token_id}


@app.get("/api/v1/diagnostics")
async def diagnostics_endpoint(request: Request):
    authorize_host(request)
    return build_diagnostics(
        engine=engine,
        resources=resources,
        event_log=event_log,
        started_at=COORDINATOR_STARTED_AT,
    )


@app.get("/benchmark/join-window")
async def join_window(request: Request):
    """Local readiness signal only. Worker registration still requires the join code."""
    if not is_local(request):
        raise HTTPException(status_code=403, detail="Local workers only")
    if JOB_ID is None:
        return "waiting"
    job = engine.get_job(JOB_ID)
    if job["status"] in {"completed", "failed", "cancelled"}:
        return "closed"
    return "open" if job["committed_tasks"] and not job["paused"] else "waiting"


@app.websocket("/ws/worker")
async def worker_connection(ws: WebSocket):
    expected_origin = "http://" + ws.headers.get("host", "")
    if ws.headers.get("origin") != expected_origin:
        await ws.close(code=1008)
        return
    await ws.accept()
    await serve_worker(ws)


def _parse_json_strict(raw: str):
    def _reject_constant(value: str):
        raise ValueError(f"Non-finite JSON constant: {value}")
    return json.loads(raw, parse_constant=_reject_constant)


def _validate_worker_frame(msg, sent_batch) -> tuple[str, dict]:
    """Validate v1 or v2 JSON protocol message or batch."""
    if isinstance(msg, list):
        if sent_batch is None or len(msg) != len(sent_batch[0]):
            raise ValueError("Unexpected result batch length")
        for result in msg:
            if not isinstance(result, dict):
                raise ValueError("Expected JSON object in batch")
            if result.get("v") == 2:
                v2_validator.validate(result)
            else:
                validator.validate(result)
            if result["type"] != "task.result":
                raise ValueError("Expected task.result in batch")
        if [task_key(result["payload"]) for result in msg] != sent_batch[0]:
            raise ValueError("Results must match the issued batch in order")
        return "batch.result", {}
    if not isinstance(msg, dict):
        raise ValueError("Expected JSON object message")
    if msg.get("v") == 2:
        v2_validator.validate(msg)
        return msg["type"], msg["payload"]
    validator.validate(msg)
    return msg["type"], msg["payload"]


async def _receive_worker_message(ws, timeout: float):
    if hasattr(ws, "receive"):
        event = await asyncio.wait_for(ws.receive(), timeout=timeout)
        if event.get("type") == "websocket.disconnect":
            raise WebSocketDisconnect(code=event.get("code", 1000))
        if event.get("bytes") is not None:
            return "binary", event["bytes"]
        return "text", event.get("text", "")
    return "text", await asyncio.wait_for(ws.receive_text(), timeout=timeout)


def _normalize_v2_result(result: dict) -> dict:
    """Convert v2 task.result (values_b64) into standard payload with iterations list."""
    if result.get("v") != 2:
        return result
    payload = dict(result["payload"])
    raw_b64 = payload.pop("values_b64")
    try:
        raw_bytes = base64.b64decode(raw_b64, validate=True)
    except Exception as exc:
        raise ValueError("Invalid base64 task result") from exc
    payload["iterations"] = list(raw_bytes)
    return {"v": 1, "type": "task.result", "payload": payload}


async def serve_worker(ws, invitation=None):
    global benchmark_elapsed

    worker_id = None
    sent_batch = None
    dispatch_timing = None
    last_dispatched_backend = None
    last_ack = None

    try:
        # ------------------------------------------
        # WORKER REGISTRATION
        # ------------------------------------------

        hello_kind, raw = await _receive_worker_message(ws, timeout=900 if invitation else 15)
        if hello_kind != "text":
            await ws.close(code=1008, reason="worker-version")
            return
        hello = _parse_json_strict(raw)
        if not isinstance(hello, dict):
            await ws.close(code=1008, reason="worker-version")
            return

        try:
            validator.validate(hello)
        except ValidationError:
            await ws.close(code=1008, reason="worker-version")
            return

        if hello["type"] != "worker.hello":
            await ws.close(code=1008)
            return

        payload = hello["payload"]

        if (not invitation and time.monotonic() >= JOIN_EXPIRES) or not secrets.compare_digest(
            payload["join_token"].encode("utf-8"),
            (invitation or JOIN_TOKEN).encode("ascii"),
        ):
            await ws.close(code=1008, reason="join-code")
            return

        if payload["slots"] != 1 or not KERNELS.intersection(payload["kernels"]):
            await ws.close(code=1008, reason="worker-version")
            return
        if len(active_connections) >= MAX_WORKERS:
            await ws.close(code=1008, reason="worker-capacity")
            return

        worker_id = uuid4().hex
        nonce = payload.get("participant_nonce")
        participant_id = worker_id
        if nonce and not invitation:
            address = ws.client.host if ws.client else ""
            participant_id = hashlib.sha256(
                f"{HOST_TOKEN}:{address}:{nonce}".encode()
            ).hexdigest()[:32]

        allowed_participant, reject_reason = resources.can_accept_worker(participant_id)
        if not allowed_participant:
            close_reason = "verification-failed" if reject_reason == "verification-failed" else "worker-capacity"
            await ws.close(code=1008, reason=close_reason)
            return

        peer_label = "internet-1" if invitation else None
        local_flag = False if invitation else is_local(ws)
        client_addr = None if invitation or not ws.client else ws.client.host

        engine.on_worker_join(worker_id, payload["kernels"], 1)
        report.register(
            worker_id,
            client_addr,
            local_flag,
            engine.get_job(JOB_ID)["committed_tasks"] if JOB_ID else None,
            peer=peer_label,
            participant_id=participant_id,
            backend=payload.get("backend"),
        )
        registered_peer = report.workers[worker_id]["peer"]
        resources.register_worker(
            worker_id=worker_id,
            participant_id=participant_id,
            peer=registered_peer,
            kernels=payload["kernels"],
            preferred_backend=payload.get("backend"),
            capabilities=payload.get("capabilities"),
            protocol_caps=payload.get("protocol_caps", ()),
        )
        active_connections.add(worker_id)
        worker_kernels[worker_id] = frozenset(payload["kernels"])
        worker_sockets[worker_id] = ws
        sync_coordinator_state()
        event_log.emit(
            "worker.joined",
            worker_id=worker_id[:8],
            participant_id=participant_id[:8],
            peer=registered_peer,
            backend=payload.get("backend"),
        )

        print(f"Worker connected: {worker_id[:8]} | Active workers: {len(active_connections)}")

        await ws.send_json(message(
            "worker.accepted",
            worker_id=worker_id,
            heartbeat_interval_ms=3000,
        ))

        # ------------------------------------------
        # WORKER COMMUNICATION LOOP
        # ------------------------------------------

        while True:
            frame_kind, raw_frame = await _receive_worker_message(ws, timeout=15)
            received_at = time.perf_counter()
            if ws.application_state is WebSocketState.DISCONNECTED:
                return

            now = time.monotonic()
            resources.touch_worker(worker_id, now=now)

            decode_started_at = time.perf_counter()
            if frame_kind == "binary":
                try:
                    is_batch, msg = decode_result_frame(raw_frame)
                except BinaryProtocolError as exc:
                    raise ValueError(str(exc)) from exc
                if is_batch:
                    if sent_batch is None or len(msg) != len(sent_batch[0]):
                        raise ValueError("Unexpected result batch length")
                    if [task_key(result["payload"]) for result in msg] != sent_batch[0]:
                        raise ValueError("Results must match the issued batch in order")
                    kind, payload = "batch.result", {}
                else:
                    msg = msg[0]
                    kind, payload = "task.result", msg["payload"]
            else:
                if not isinstance(raw_frame, str):
                    raise ValueError("Expected text frame")
                msg = _parse_json_strict(raw_frame)
                kind, payload = _validate_worker_frame(msg, sent_batch)

            if "worker_id" in payload and payload["worker_id"] != worker_id:
                await ws.close(code=1008)
                return

            w_rec = resources.workers.get(worker_id)
            if w_rec is not None and w_rec.quarantined:
                await ws.close(code=1008, reason="verification-failed")
                return

            # --------------------------------------
            # WORKER READY
            # --------------------------------------

            if kind == "worker.ready":
                if payload["free_slots"] != 1:
                    await ws.close(code=1008)
                    return

                sync_coordinator_state(now=now)
                if JOB_ID is None or engine.active_job_id() != JOB_ID:
                    await ws.send_json(message("worker.idle", retry_after_ms=100))
                    continue

                if sent_batch is not None:
                    raise ValueError("Previous batch still outstanding")

                pending = engine.pending_tiles(JOB_ID)
                compatible = {
                    wid: (
                        row["participant_id"],
                        row["preferred_backend"]
                        if report.kernel in GPU_KERNELS and report.backend_policy == "auto"
                        else "cpu",
                    )
                    for wid, row in report.workers.items()
                    if wid in active_connections and supports_backend(wid, report.kernel, report.backend_policy)
                }
                eligible = scheduler.eligible(compatible, pending)
                if worker_id not in eligible:
                    await ws.send_json(message("worker.idle", retry_after_ms=100))
                    continue

                limit = scheduler.limit(worker_id, pending, len(eligible))
                assignments = engine.claim_batch(worker_id, limit, now)

                # Speculative straggler recovery when primary queue is empty in adaptive mode.
                if not assignments and pending == 0 and scheduler.mode == "adaptive" and worker_id in compatible:
                    stragglers = scheduler.detect_stragglers(engine.active_assignments(JOB_ID), now)
                    for straggler in stragglers:
                        backup = engine.claim_speculative_backup(worker_id, straggler.task_id, now)
                        if backup is not None:
                            assignments = [backup]
                            event_log.emit(
                                "scheduler.speculative_backup",
                                job_id=JOB_ID,
                                task_id=straggler.task_id,
                                backup_worker=worker_id[:8],
                                slow_worker=straggler.worker_id[:8],
                            )
                            break

                if not assignments:
                    await ws.send_json(message("worker.idle", retry_after_ms=100))
                else:
                    chosen_backend = (
                        report.backend_policy
                        if report.backend_policy != "auto"
                        else resources.select_backend(
                            worker_id=worker_id,
                            kernel=report.kernel,
                            policy="auto",
                            gpu_kernels=GPU_KERNELS,
                            now=now,
                        )
                    )
                    for assignment in assignments:
                        if report.kernel == CONVOLUTION:
                            assignment["v"] = 2
                        if report.backend_policy != "auto":
                            assignment["payload"]["backend"] = report.backend_policy
                        elif report.kernel in GPU_KERNELS and chosen_backend == "cpu" and report.workers[worker_id].get("preferred_backend") == "webgpu":
                            assignment["payload"]["backend"] = "cpu"
                    report.record_dispatch(worker_id, len(assignments))
                    keys = [task_key(task["payload"]) for task in assignments]
                    sent_at = time.perf_counter()
                    gap = (
                        (sent_at - last_ack[1]) * 1000
                        if last_ack and last_ack[0] == keys[0][0] else None
                    )
                    dispatch_timing = (keys, sent_at, gap)
                    last_dispatched_backend = chosen_backend
                    if scheduler.mode == "single" and report.kernel != CONVOLUTION:
                        await ws.send_json(assignments[0])
                    elif scheduler.mode == "single":
                        await ws.send_json(assignments[0])
                    else:
                        sent_batch = (keys, now)
                        await ws.send_json(assignments)

            elif kind in {"task.result", "batch.result"}:
                decode_ms = (time.perf_counter() - decode_started_at) * 1000
                if (sent_batch is not None) != (kind == "batch.result"):
                    raise ValueError("Unexpected result format")
                sync_coordinator_state(now=now)
                raw_results = msg if sent_batch else [msg]
                normalize_started_at = time.perf_counter()
                results = [_normalize_v2_result(item) for item in raw_results]
                decode_ms += (time.perf_counter() - normalize_started_at) * 1000
                tracked_job_id = results[0]["payload"]["job_id"]
                result_report = report
                result_scheduler = scheduler
                current_job_batch = (
                    JOB_ID is not None
                    and all(item["payload"]["job_id"] == JOB_ID for item in results)
                )
                if current_job_batch and report.backend_policy != "auto" and any(
                    result["payload"].get("backend") != report.backend_policy for result in results
                ):
                    raise ValueError("Worker did not use the required backend")
                acknowledgements = []
                changed_backend = False
                result_timing = ResultTiming()

                for result in results:
                    result_payload = dict(result["payload"])
                    backend = result_payload.pop("backend", "unreported")
                    stats = result_report.workers[worker_id]
                    if current_job_batch and backend == "webgpu" and stats["preferred_backend"] == "cpu":
                        raise ValueError("CPU worker reported a GPU result")
                    result_job = engine._jobs.get(result_payload["job_id"])
                    verify_mode = result_job.verification_mode if result_job is not None else "none"
                    do_spot_check = False
                    if verify_mode == "spot_check" and w_rec is not None:
                        do_spot_check = should_spot_check(
                            reliability_score=w_rec.reliability_score,
                            spot_check_passes=w_rec.spot_check_passes,
                            committed_count=w_rec.committed_tasks,
                        )
                    if do_spot_check:
                        def log_verifier_unavailable(error):
                            event_log.emit(
                                "coordinator.verifier_unavailable",
                                level="ERROR",
                                job_id=result_payload["job_id"],
                                task_id=result_payload["task_id"],
                                worker_id=worker_id[:8],
                                error=error,
                            )

                        ack = await engine.on_worker_result_with_spot_check(
                            worker_id, result_payload, now, timing=result_timing,
                            on_verifier_unavailable=log_verifier_unavailable,
                        )
                        now = time.monotonic()
                    else:
                        ack = engine.on_worker_result(worker_id, result_payload, now, timing=result_timing)
                    ack_status = ack["payload"]["status"]
                    if ack_status == "committed":
                        channels = result_job.channels if result_job is not None else 1
                        pixel_count = len(result_payload["iterations"]) // max(1, channels)
                        result_report.commit(worker_id, pixel_count)
                        if do_spot_check:
                            result_report.spot_checked_tiles += 1
                            resources.record_spot_check(worker_id, True)
                        counts = stats["tiles_by_backend"]
                        counts[backend] = counts.get(backend, 0) + 1
                        if (
                            backend == "cpu"
                            and last_dispatched_backend == "webgpu"
                            and result_report.kernel in GPU_KERNELS
                            and result_report.backend_policy == "auto"
                            and stats.get("preferred_backend") == "webgpu"
                        ):
                            result_scheduler.forget(worker_id)
                            changed_backend = True
                    elif ack_status == "rejected":
                        if do_spot_check and result_job is not None and result_job.spot_check_failures > result_report.spot_check_failures:
                            result_report.spot_check_failures += 1
                            resources.record_spot_check(worker_id, False, "spot-check mismatch")
                            event_log.emit(
                                "security.spot_check_failed",
                                level="ERROR",
                                job_id=result_payload["job_id"],
                                task_id=result_payload["task_id"],
                                worker_id=worker_id[:8],
                            )
                        else:
                            resources.record_failure(worker_id, "rejected")
                        if w_rec is not None:
                            result_scheduler.set_reliability(worker_id, w_rec.reliability_score, w_rec.quarantined)
                    acknowledgements.append(ack)

                statuses = {ack["payload"]["status"] for ack in acknowledgements}
                all_committed = statuses == {"committed"}
                processed_at = time.perf_counter()
                scheduler_sampled_at = time.monotonic()
                committed_keys = [task_key(result["payload"]) for result in results]
                matches_dispatch = dispatch_timing is not None and committed_keys == dispatch_timing[0]
                measured = all_committed and current_job_batch and matches_dispatch
                if measured:
                    in_flight_ms = (received_at - dispatch_timing[1]) * 1000
                    compute_total_ms = sum(item["payload"]["compute_ms"] for item in results)
                    result_report.record_timing(
                        worker_id,
                        in_flight_ms=in_flight_ms,
                        result_processing_ms=(processed_at - received_at) * 1000,
                        compute_ms=compute_total_ms,
                        between_assignments_ms=dispatch_timing[2],
                        protocol_decode_ms=decode_ms,
                        result_timing=result_timing,
                    )
                    total_pixels = sum(
                        len(item["payload"]["iterations"])
                        // max(1, engine._jobs[item["payload"]["job_id"]].channels
                               if item["payload"]["job_id"] in engine._jobs else 1)
                        for item in results
                    )
                    last_backend = results[-1]["payload"].get("backend", "cpu")
                    resources.record_commit(
                        worker_id=worker_id,
                        kernel=result_report.kernel,
                        backend=last_backend,
                        tile_count=len(results),
                        pixels=total_pixels,
                        duration_s=max(0.0001, in_flight_ms / 1000.0),
                        compute_ms=compute_total_ms,
                        now=now,
                        gpu_fallback=changed_backend,
                    )
                    if w_rec is not None:
                        result_scheduler.set_reliability(worker_id, w_rec.reliability_score, w_rec.quarantined)
                dispatch_timing = None
                last_dispatched_backend = None
                reply = acknowledgements if sent_batch else acknowledgements[0]
                if sent_batch and all_committed and current_job_batch and not changed_backend:
                    duration = scheduler_sampled_at - sent_batch[1]
                    compute = sum(item["payload"]["compute_ms"] for item in results) / 1000
                    result_scheduler.observe(
                        worker_id,
                        len(results),
                        duration,
                        relay_compute=compute if invitation else None,
                        sampled_at=now,
                    )
                    timings = result_scheduler.relay_timings.get(worker_id)
                    if timings:
                        result_report.workers[worker_id].update(
                            compute_ms_per_tile=round(timings[0] * 1000, 2),
                            batch_overhead_ms=round(timings[1] * 1000, 2),
                        )
                    else:
                        result_report.workers[worker_id].pop("compute_ms_per_tile", None)
                        result_report.workers[worker_id].pop("batch_overhead_ms", None)
                sent_batch = None
                if tracked_job_id in engine._jobs:
                    snapshot = engine.get_job(tracked_job_id)
                    print(
                        f"Worker {worker_id[:8]} | "
                        f"Completed "
                        f"{snapshot['committed_tasks']}/"
                        f"{snapshot['total_tasks']} tiles"
                    )

                sync_coordinator_state(now=now)

                if ws.application_state is not WebSocketState.CONNECTED:
                    return
                await ws.send_json(reply)
                last_ack = (committed_keys[0][0], time.perf_counter()) if measured else None
                # Issued work can expire, be cancelled, or lose a speculative
                # race while the worker is still computing.
                if not all_committed and not (matches_dispatch and statuses <= {"committed", "stale"}):
                    await ws.close(code=1008)
                    return

            elif kind == "task.failed":
                sync_coordinator_state(now=now)
                ack = engine.on_worker_failed(worker_id, payload, now)
                if ack["payload"]["status"] != "stale":
                    resources.record_failure(worker_id, payload.get("code", "compute_error"))
                    if w_rec is not None:
                        scheduler.set_reliability(worker_id, w_rec.reliability_score, w_rec.quarantined)
                    if payload.get("code") == "unsupported" and worker_id in engine._workers:
                        worker_kernels[worker_id] = engine._workers[worker_id].kernels
                sync_coordinator_state(now=now)
                await ws.send_json(ack)
                await ws.close(code=1000)
                return

            elif kind == "worker.heartbeat":
                sync_coordinator_state(now=now)

            elif kind == "worker.leave":
                await ws.close(code=1000)
                return

            else:
                await ws.close(code=1008)
                return

    except WebSocketDisconnect:
        pass
    except (ValueError, ValidationError, asyncio.TimeoutError, RecursionError, TypeError):
        if ws.application_state is WebSocketState.CONNECTED:
            await ws.close(code=1008)
    finally:
        if worker_id is not None:
            leave_now = time.monotonic()
            engine.on_worker_leave(worker_id, leave_now)
            resources.disconnect_worker(worker_id)
            active_connections.discard(worker_id)
            scheduler.forget(worker_id)
            worker_kernels.pop(worker_id, None)
            worker_sockets.pop(worker_id, None)
            sync_coordinator_state(now=leave_now)
            event_log.emit("worker.disconnected", worker_id=worker_id[:8])
            print(f"Worker disconnected: {worker_id[:8]} | Active workers: {len(active_connections)}")


# --------------------------------------------------
# STATIC COMPUTATIONAL RESOURCES
# --------------------------------------------------

app.mount(
    "/runtime",
    StaticFiles(directory=ROOT / "packages/worker-runtime"),
    name="runtime",
)

app.mount(
    "/image-batch",
    StaticFiles(directory=ROOT / "packages" / "image-batch", html=True),
    name="image-batch",
)

app.mount(
    "/kernels",
    StaticFiles(directory=ROOT / "packages/compute-kernels"),
    name="kernels",
)
