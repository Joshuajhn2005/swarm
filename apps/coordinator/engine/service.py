"""Synchronous computation engine. The coordinator serializes calls."""
from array import array
import asyncio
import base64
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import islice
import json
import math
import struct
import time
from uuid import uuid4

from apps.coordinator.engine.verification import (
    CONVOLUTION_PRESETS,
    VerifierUnavailableError,
    verify_tile,
    verify_tile_isolated,
)

_DEFAULT_VERIFY_TILE = verify_tile

KERNEL = 'mandelbrot.v1'
MONTE_CARLO = 'monte-carlo.v1'
CONVOLUTION = 'convolution.v1'
KERNELS = frozenset({KERNEL, MONTE_CARLO, CONVOLUTION})
GPU_KERNELS = frozenset({MONTE_CARLO, CONVOLUTION})
TERMINAL = {'completed', 'cancelled', 'failed'}


@dataclass(slots=True)
class ResultTiming:
    validation_ms: float = 0.0
    spot_check_ms: float = 0.0
    spot_check_samples: int = 0
    sqlite_tile_write_ms: float = 0.0
    sqlite_tile_write_samples: int = 0


def _int(value, lo, hi):
    return type(value) is int and lo <= value <= hi


def _id(value):
    return isinstance(value, str) and 1 <= len(value) <= 128


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _parse_iso_utc(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _message(kind, **payload):
    return {'v': 1, 'type': kind, 'payload': payload}


def _extract_clamped_patch(pixels: bytes, w: int, h: int, channels: int,
                           x0: int, y0: int, tw: int, th: int, radius: int) -> str:
    patch_w = tw + 2 * radius
    patch_h = th + 2 * radius
    patch = bytearray(patch_w * patch_h * channels)
    for py in range(patch_h):
        sy = min(h - 1, max(0, y0 - radius + py))
        src_row = sy * w
        dst_row = py * patch_w
        for px in range(patch_w):
            sx = min(w - 1, max(0, x0 - radius + px))
            s_idx = (src_row + sx) * channels
            d_idx = (dst_row + px) * channels
            patch[d_idx:d_idx + channels] = pixels[s_idx:s_idx + channels]
    return base64.b64encode(bytes(patch)).decode('ascii')


def _validate_convolution_input(raw: dict) -> tuple[int, int, int, bytes, int, list[int], int, int, dict]:
    if not isinstance(raw, dict):
        raise ValueError('invalid convolution input')
    w = raw.get('image_width')
    h = raw.get('image_height')
    channels = raw.get('channels', 1)
    if not _int(w, 1, 2048) or not _int(h, 1, 2048) or channels not in (1, 4):
        raise ValueError('invalid image dimensions or channel count')
    pixels_b64 = raw.get('pixels_b64')
    if not isinstance(pixels_b64, str) or not pixels_b64:
        raise ValueError('missing pixels_b64')
    expected_bytes = w * h * channels
    max_b64_len = ((expected_bytes + 2) // 3) * 4
    if len(pixels_b64) > max_b64_len:
        raise ValueError('pixel payload length does not match image geometry')
    try:
        pixels = base64.b64decode(pixels_b64, validate=True)
    except Exception as exc:
        raise ValueError('invalid base64 image payload') from exc
    if len(pixels) != expected_bytes:
        raise ValueError('pixel payload length does not match image geometry')

    preset = raw.get('preset')
    if preset is not None:
        if preset not in CONVOLUTION_PRESETS:
            raise ValueError('unknown convolution preset')
        spec = CONVOLUTION_PRESETS[preset]
        ksize = spec['kernel_size']
        weights = list(spec['weights'])
        divisor = spec['divisor']
        bias = spec['bias']
    else:
        ksize = raw.get('kernel_size', 3)
        weights = raw.get('weights')
        divisor = raw.get('divisor', 1)
        bias = raw.get('bias', 0)
        if ksize not in (3, 5) or not isinstance(weights, list) or len(weights) != ksize * ksize:
            raise ValueError('invalid convolution kernel weights')
        if not all(_int(wt, -1024, 1024) for wt in weights):
            raise ValueError('convolution weights must be integers in -1024..1024')
        if not _int(divisor, 1, 65536) or not _int(bias, -1024, 1024):
            raise ValueError('invalid convolution divisor or bias')

    meta = {
        'image_width': w,
        'image_height': h,
        'channels': channels,
        'kernel_size': ksize,
        'weights': weights,
        'divisor': divisor,
        'bias': bias,
        'preset': preset,
        'pixels_b64': pixels_b64,
    }
    return w, h, channels, pixels, ksize, weights, divisor, bias, meta


@dataclass(frozen=True)
class Assignment:
    job_id: str
    task_id: str
    worker_id: str
    attempt_id: str
    deadline: float
    assigned_at: float
    is_backup: bool = False


@dataclass
class Job:
    job_id: str
    kernel: str
    width: int
    height: int
    max_iterations: int
    created_at: str
    created_mono: float
    tiles: dict
    pending: deque
    pixels: array | bytearray
    backend_policy: str = 'auto'
    scheduling: str = 'single'
    priority: int = 50
    owner: str = 'host'
    deadline_ms: int | None = None
    channels: int = 1
    extra_input: dict | None = None
    seq: int = 0
    status: str = 'queued'
    paused: bool = False
    recovered: bool = False
    attempts: dict = field(default_factory=dict)
    active: dict = field(default_factory=dict)
    backups: dict = field(default_factory=dict)
    committed: set = field(default_factory=set)
    finished_mono: float | None = None
    error: str | None = None
    spot_checked_tiles: int = 0
    spot_check_failures: int = 0
    verification_mode: str = 'none'
    verification_status: str = 'unverified'
    activated_at: str | None = None
    deadline_at: str | None = None
    deadline_mono: float | None = None


@dataclass
class Worker:
    kernels: frozenset
    connected: bool = True
    assignments: dict = field(default_factory=dict)
    completed_tasks: int = 0
    throughput: float | None = None


class EngineService:
    """Engine port per integration-contract-v1.md; single serialized caller."""

    def __init__(self, *, clock=time.monotonic, wall_clock=None, lease_ms=30000, max_attempts=3, store=None):
        if not _int(lease_ms, 1, 3600000) or not _int(max_attempts, 1, 100):
            raise ValueError('invalid lease or attempt limit')
        self._clock = clock
        self._wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._lease_ms = lease_ms
        self._max_attempts = max_attempts
        self._jobs: dict[str, Job] = {}
        self._workers: dict[str, Worker] = {}
        self._active_job: str | None = None
        self._queue: list[str] = []
        self._seq = 0
        self.store = store
        self.verifier_failures = 0
        self.last_verifier_error: str | None = None

    def _now(self, now=None):
        value = self._clock() if now is None else now
        if not _number(value):
            raise ValueError('invalid monotonic time')
        return float(value)

    def _queue_position(self, job: Job) -> int | None:
        if job.job_id == self._active_job:
            return 0
        if job.job_id in self._queue:
            ordered = self._ordered_queue()
            return ordered.index(job.job_id) + 1
        return None

    def _ordered_queue(self) -> list[str]:
        return sorted(
            [jid for jid in self._queue if jid in self._jobs and self._jobs[jid].status == 'queued'],
            key=lambda jid: (-self._jobs[jid].priority, self._jobs[jid].seq),
        )

    def _snapshot(self, job: Job, now: float, *, queue_positions: dict[str, int] | None = None) -> dict:
        end = job.finished_mono if job.finished_mono is not None else now
        snap = dict(
            job_id=job.job_id,
            kernel=job.kernel,
            status=job.status,
            paused=job.paused,
            recovered=job.recovered,
            total_tasks=len(job.tiles),
            committed_tasks=len(job.committed),
            backend_policy=job.backend_policy,
            created_at=job.created_at,
            elapsed_ms=max(0, int((end - job.created_mono) * 1000)),
            error=job.error,
        )
        # Additive commercial metadata fields (preserved cleanly in snapshots)
        snap['priority'] = job.priority
        snap['owner'] = job.owner
        snap['scheduling'] = job.scheduling
        snap['channels'] = job.channels
        snap['width'] = job.width
        snap['height'] = job.height
        if queue_positions is not None:
            snap['queue_position'] = queue_positions.get(job.job_id) if job.status == 'queued' else None
        else:
            snap['queue_position'] = self._queue_position(job)
        snap['verification_status'] = job.verification_status
        snap['spot_checked_tiles'] = job.spot_checked_tiles
        snap['spot_check_failures'] = job.spot_check_failures
        snap['activated_at'] = job.activated_at
        snap['deadline_at'] = job.deadline_at
        return snap

    def _wall_now(self) -> datetime:
        value = self._wall_clock()
        if not isinstance(value, datetime):
            raise ValueError('invalid wall clock time')
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)

    def _activate_job(self, job: Job, now_mono: float, *, persist: bool = True,
                      legacy_created_fallback: bool = False) -> None:
        wall_now = self._wall_now()
        fresh_deadline = False
        if job.activated_at is None:
            if legacy_created_fallback:
                created_dt = _parse_iso_utc(job.created_at) or wall_now
                job.activated_at = created_dt.isoformat()
            else:
                job.activated_at = wall_now.isoformat()
                job.created_mono = now_mono
                fresh_deadline = True
        if job.deadline_ms is not None:
            if job.deadline_at is None:
                base_dt = _parse_iso_utc(job.activated_at) or wall_now
                job.deadline_at = (base_dt + timedelta(milliseconds=job.deadline_ms)).isoformat()
            if fresh_deadline:
                job.deadline_mono = now_mono + job.deadline_ms / 1000.0
            else:
                deadline_dt = _parse_iso_utc(job.deadline_at)
                if deadline_dt is not None:
                    job.deadline_mono = now_mono + (deadline_dt - wall_now).total_seconds()
        if persist and self.store is not None:
            self.store.set_activation(job.job_id, job.activated_at, job.deadline_at)

    def create_job(
        self,
        input: dict,
        *,
        scheduling='single',
        backend_policy='auto',
        allow_queue: bool = False,
        priority: int = 50,
        owner: str = 'host',
        deadline_ms: int | None = None,
        verification_mode: str = 'none',
        idempotency_key: str | None = None,
        submission_fingerprint: str | None = None,
    ) -> dict:
        if not isinstance(input, dict):
            raise ValueError('invalid job fields')
        kernel = input.get('kernel')
        if not isinstance(kernel, str) or kernel not in KERNELS:
            raise ValueError('invalid job parameters')
        if not _int(priority, 0, 100):
            raise ValueError('priority must be 0..100')
        if not isinstance(owner, str) or not 1 <= len(owner) <= 64:
            raise ValueError('invalid owner')
        if deadline_ms is not None and not _int(deadline_ms, 1000, 86_400_000):
            raise ValueError('invalid deadline_ms')
        if verification_mode not in ('none', 'spot_check'):
            raise ValueError('unsupported verification mode')
        if backend_policy not in ('auto', 'cpu', 'webgpu') or (
            backend_policy == 'webgpu' and kernel not in GPU_KERNELS
        ):
            raise ValueError('unsupported backend policy for this kernel')
        if self._active_job is not None and not allow_queue:
            raise ValueError('one active job allowed')

        now = self._now()
        jid = uuid4().hex
        created_at = self._wall_now().isoformat()
        self._seq += 1

        if kernel in (KERNEL, MONTE_CARLO):
            if set(input) != {'kernel', 'image_width', 'image_height', 'max_iterations'}:
                raise ValueError('invalid job fields')
            w, h, m = input['image_width'], input['image_height'], input['max_iterations']
            if not _int(w, 1, 2048) or not _int(h, 1, 2048) or not _int(m, 1, 4096):
                raise ValueError('invalid job parameters')
            job = self._build_job(jid, kernel, w, h, m, created_at, now)
        else:
            w, h, channels, pixels, ksize, weights, divisor, bias, meta = _validate_convolution_input(input)
            job = self._build_convolution_job(
                jid, w, h, channels, pixels, ksize, weights, divisor, bias, meta, created_at, now
            )

        job.backend_policy = backend_policy
        job.scheduling = scheduling
        job.priority = priority
        job.owner = owner
        job.deadline_ms = deadline_ms
        job.verification_mode = verification_mode
        job.seq = self._seq
        activate_now = self._active_job is None
        if activate_now:
            self._activate_job(job, now, persist=False)
        if self.store is not None:
            self.store.create(
                job, scheduling, idempotency_key=idempotency_key,
                submission_fingerprint=submission_fingerprint,
            )
        self._jobs[jid] = job
        if activate_now:
            self._active_job = jid
        else:
            self._queue.append(jid)
        return self._snapshot(job, now)

    def _build_job(self, jid, kernel, w, h, m, created_at, now):
        tiles = {}
        for y in range(0, h, 64):
            for x in range(0, w, 64):
                tid = f'{jid}:{x}:{y}'
                tiles[tid] = dict(
                    image_width=w, image_height=h, x=x, y=y,
                    width=min(64, w - x), height=min(64, h - y), max_iterations=m
                )
        return Job(
            jid, kernel, w, h, m, created_at, now, tiles,
            deque(tiles), array('H', [0]) * (w * h)
        )

    def _build_convolution_job(self, jid, w, h, channels, pixels, ksize, weights,
                               divisor, bias, meta, created_at, now):
        radius = (ksize - 1) // 2
        tiles = {}
        for y in range(0, h, 64):
            for x in range(0, w, 64):
                tw = min(64, w - x)
                th = min(64, h - y)
                tid = f'{jid}:{x}:{y}'
                tiles[tid] = {
                    'image_width': w,
                    'image_height': h,
                    'x': x,
                    'y': y,
                    'width': tw,
                    'height': th,
                    'channels': channels,
                    'kernel_size': ksize,
                    'weights': weights,
                    'divisor': divisor,
                    'bias': bias,
                    'patch_b64': _extract_clamped_patch(pixels, w, h, channels, x, y, tw, th, radius),
                }
        return Job(
            jid, CONVOLUTION, w, h, 255, created_at, now, tiles,
            deque(tiles), bytearray(w * h * channels),
            channels=channels, extra_input=meta,
        )

    def _restore_row(self, row, tiles, now):
        kernel = row['kernel']
        if kernel == CONVOLUTION and row['input_json']:
            meta = json.loads(row['input_json'])
            w, h, channels, pixels, ksize, weights, divisor, bias, clean_meta = _validate_convolution_input(meta)
            job = self._build_convolution_job(
                row['id'], w, h, channels, pixels, ksize, weights, divisor, bias, clean_meta,
                row['created_at'], now
            )
        else:
            job = self._build_job(
                row['id'], kernel, row['width'], row['height'],
                row['iterations'], row['created_at'], now
            )
        job.backend_policy = row['backend_policy']
        job.scheduling = row['scheduling']
        job.priority = row['priority'] if 'priority' in row.keys() else 50
        job.owner = row['owner'] if 'owner' in row.keys() else 'host'
        job.deadline_ms = row['deadline_ms'] if 'deadline_ms' in row.keys() else None
        job.verification_status = row['verification_status'] if 'verification_status' in row.keys() else 'unverified'
        job.verification_mode = row['verification_mode']
        job.spot_checked_tiles = row['spot_checked_tiles']
        job.spot_check_failures = row['spot_check_failures'] if 'spot_check_failures' in row.keys() else 0
        job.activated_at = row['activated_at'] if 'activated_at' in row.keys() else None
        job.deadline_at = row['deadline_at'] if 'deadline_at' in row.keys() else None
        job.recovered = True
        for tile in tiles:
            tid = tile['tile_id']
            job.attempts[tid] = tile['attempts']
            if tile['result'] is not None:
                if kernel == CONVOLUTION:
                    values = list(tile['result'])
                else:
                    values = [value for (value,) in struct.iter_unpack('<H', tile['result'])]
                self._write_tile(job, job.tiles[tid], values)
                job.committed.add(tid)
        job.pending = deque(tid for tid in job.tiles if tid not in job.committed)
        self._jobs[job.job_id] = job
        return job

    def restore_latest(self):
        saved = self.store.latest() if self.store is not None else None
        if saved is None:
            return None
        row, tiles = saved
        now = self._now()
        job = self._restore_row(row, tiles, now)
        if row['status'] in TERMINAL:
            self._finish(job, row['status'], now, row['error'], persist=False)
        elif any(job.attempts.get(tid, 0) >= self._max_attempts for tid in job.pending):
            self._finish(job, 'failed', now, 'task retry budget exhausted')
        else:
            self._active_job = job.job_id
            legacy = job.activated_at is None and bool(tiles or row['status'] == 'running')
            self._activate_job(job, now, persist=True, legacy_created_fallback=legacy)
            self.tick(now)
        return row['id'], (row['width'], row['iterations']), row['scheduling']

    def restore_all(self) -> list[dict]:
        """Restore active and queued jobs from persistent storage on startup."""
        if self.store is None:
            return []
        entries = self.store.load_resumable()
        if not entries:
            return []
        now = self._now()
        for row, tiles in entries:
            self._seq += 1
            job = self._restore_row(row, tiles, now)
            job.seq = self._seq
            if row['status'] in TERMINAL:
                self._finish(job, row['status'], now, row['error'], persist=False)
            elif any(job.attempts.get(tid, 0) >= self._max_attempts for tid in job.pending):
                self._finish(job, 'failed', now, 'task retry budget exhausted')
            # Older databases recorded tile claims while leaving the job queued.
            elif self._active_job is None and (
                row['status'] == 'running' or tiles or job.activated_at is not None
            ):
                if row['status'] == 'running' or tiles:
                    job.status = 'running'
                self._active_job = job.job_id
                legacy = job.activated_at is None and bool(tiles or row['status'] == 'running')
                self._activate_job(job, now, persist=True, legacy_created_fallback=legacy)
            else:
                self._queue.append(job.job_id)
        if self._active_job is None:
            self.promote_next_job(now)
        else:
            self.tick(now)
        return [self._snapshot(self._jobs[row['id']], now) for row, _ in entries]

    def promote_next_job(self, now: float | None = None) -> str | None:
        if self._active_job is not None:
            return self._active_job
        ordered = self._ordered_queue()
        if not ordered:
            return None
        next_id = ordered[0]
        self._queue.remove(next_id)
        self._active_job = next_id
        job = self._jobs[next_id]
        self._activate_job(job, self._now(now), persist=True)
        return next_id

    def active_job_id(self) -> str | None:
        return self._active_job

    def queue_depth(self) -> int:
        return len(self._ordered_queue())

    def set_paused(self, job_id, paused):
        job = self._jobs[job_id]
        if job.status in TERMINAL:
            raise ValueError('Job is already terminal')
        job.paused = paused
        return self.get_job(job_id)

    def get_job(self, job_id: str) -> dict:
        return self._snapshot(self._jobs[job_id], self._now())

    def list_jobs(self, *, status: str | None = None) -> list[dict]:
        now = self._now()
        positions = {jid: idx for idx, jid in enumerate(self._ordered_queue())}
        jobs = [self._snapshot(job, now, queue_positions=positions) for job in self._jobs.values()]
        if status:
            jobs = [j for j in jobs if j['status'] == status]
        return jobs

    def evict_terminal_jobs(self, *, max_retained: int = 64, exclude: set[str] | frozenset[str] = ()) -> int:
        """Drop oldest terminal jobs from RAM once count exceeds max_retained."""
        protected = set(exclude or ())
        if self._active_job is not None:
            protected.add(self._active_job)
        terminal = [
            jid for jid, job in self._jobs.items()
            if job.status in TERMINAL and jid not in protected
        ]
        excess = len(terminal) - max(0, int(max_retained))
        if excess <= 0:
            return 0
        removed = 0
        for jid in terminal[:excess]:
            self._jobs.pop(jid, None)
            removed += 1
        return removed

    def list_workers(self) -> list[dict]:
        return [
            dict(
                worker_id=wid,
                status=('disconnected' if not w.connected else 'computing' if w.assignments else 'connected'),
                slots=1,
                completed_tasks=w.completed_tasks,
                throughput_pixels_per_s=w.throughput,
            )
            for wid, w in self._workers.items()
        ]

    def on_worker_join(self, worker_id: str, kernels: list[str], slots: int) -> None:
        if (
            not _id(worker_id)
            or not _int(slots, 1, 4)
            or not isinstance(kernels, list)
            or not 1 <= len(kernels) <= 16
            or not all(_id(k) for k in kernels)
        ):
            raise ValueError('invalid worker registration')
        if worker_id in self._workers and self._workers[worker_id].connected:
            raise ValueError('worker already connected')
        self._workers[worker_id] = Worker(frozenset(kernels))

    def _detach(self, job, assignment):
        if assignment.is_backup:
            job.backups.pop(assignment.task_id, None)
        else:
            job.active.pop(assignment.task_id, None)
        worker = self._workers[assignment.worker_id]
        worker.assignments.pop(assignment.task_id, None)

    def _finish(self, job, status, now, error=None, *, persist=True):
        if job.status in TERMINAL:
            return
        if persist and self.store is not None:
            self.store.finish(job.job_id, status, error, verification_status=job.verification_status)
        job.paused = False
        for a in list(job.active.values()) + list(job.backups.values()):
            self._detach(job, a)
        job.pending.clear()
        if job.job_id in self._queue:
            self._queue.remove(job.job_id)
        job.status, job.finished_mono, job.error = status, now, error
        if self._active_job == job.job_id:
            self._active_job = None
            self.promote_next_job(now)

    def _retry(self, job, assignment, now):
        self._detach(job, assignment)
        if assignment.is_backup:
            return
        tid = assignment.task_id
        if tid in job.committed:
            return
        if job.attempts[tid] >= self._max_attempts:
            self._finish(job, 'failed', now, 'task retry budget exhausted')
        else:
            job.pending.append(tid)

    def tick(self, now: float) -> list[Assignment]:
        now = self._now(now)
        expired: list[Assignment] = []
        if self._active_job is None:
            return expired
        job = self._jobs[self._active_job]
        if job.deadline_mono is not None and job.status not in TERMINAL:
            if now >= job.deadline_mono:
                self._finish(job, 'failed', now, 'job deadline exceeded')
                return expired
        for a in list(job.active.values()) + list(job.backups.values()):
            if job.status in TERMINAL:
                break
            if now >= a.deadline:
                expired.append(a)
                self._retry(job, a, now)
        return expired

    def on_worker_ready(self, worker_id: str, free_slots: int, now: float) -> dict:
        if not _int(free_slots, 1, 1):
            raise ValueError('invalid ready or disconnected worker')
        assignments = self.claim_batch(worker_id, 1, now)
        return assignments[0] if assignments else _message('worker.idle', retry_after_ms=500)

    def claim_batch(self, worker_id: str, limit: int, now: float) -> list[dict]:
        """Lease up to four tiles for sequential execution by one worker."""
        now = self._now(now)
        worker = self._workers.get(worker_id)
        if worker is None or not worker.connected or not _int(limit, 1, 4):
            raise ValueError('invalid ready or disconnected worker')
        self.tick(now)
        if worker.assignments:
            raise ValueError('worker already has an active assignment')
        job = self._jobs.get(self._active_job)
        if job is None or job.paused or not job.pending or job.kernel not in worker.kernels:
            return []
        assignments = []
        count = min(limit, len(job.pending))
        if self.store is not None:
            self.store.claim(job.job_id, list(islice(job.pending, count)))
        for _ in range(count):
            tid = job.pending.popleft()
            job.attempts[tid] = job.attempts.get(tid, 0) + 1
            attempt = Assignment(job.job_id, tid, worker_id, uuid4().hex, now + self._lease_ms / 1000, now)
            job.active[tid] = worker.assignments[tid] = attempt
            assignments.append(_message(
                'task.assign',
                job_id=job.job_id,
                task_id=tid,
                attempt_id=attempt.attempt_id,
                kernel=job.kernel,
                lease_ms=self._lease_ms,
                input=dict(job.tiles[tid]),
            ))
        job.status = 'running'
        return assignments

    def claim_speculative_backup(self, worker_id: str, task_id: str, now: float) -> dict | None:
        """Issue one speculative backup attempt for a slow active task when queue is empty."""
        now = self._now(now)
        worker = self._workers.get(worker_id)
        if worker is None or not worker.connected or worker.assignments:
            return None
        job = self._jobs.get(self._active_job)
        if (
            job is None
            or job.paused
            or job.pending
            or job.kernel not in worker.kernels
            or task_id in job.committed
            or task_id in job.backups
        ):
            return None
        primary = job.active.get(task_id)
        if primary is None or primary.worker_id == worker_id:
            return None
        attempt = Assignment(
            job.job_id, task_id, worker_id, uuid4().hex,
            now + self._lease_ms / 1000, now, is_backup=True
        )
        job.backups[task_id] = worker.assignments[task_id] = attempt
        return _message(
            'task.assign',
            job_id=job.job_id,
            task_id=task_id,
            attempt_id=attempt.attempt_id,
            kernel=job.kernel,
            lease_ms=self._lease_ms,
            input=dict(job.tiles[task_id]),
        )

    def committed_pixels(self, job_id):
        job = self._jobs[job_id]
        return sum(job.tiles[tid]['width'] * job.tiles[tid]['height'] for tid in job.committed)

    def pending_tiles(self, job_id: str) -> int:
        return len(self._jobs[job_id].pending)

    def active_assignments(self, job_id: str) -> list[Assignment]:
        job = self._jobs.get(job_id)
        return list(job.active.values()) if job else []

    def _identify(self, payload, fields):
        if not isinstance(payload, dict) or set(payload) != set(fields) | {'job_id', 'task_id', 'attempt_id'}:
            raise ValueError('invalid task response fields')
        ids = {k: payload[k] for k in ('job_id', 'task_id', 'attempt_id')}
        if not all(_id(v) for v in ids.values()):
            raise ValueError('invalid task response IDs')
        return ids

    def _match(self, worker_id, ids):
        job = self._jobs.get(ids['job_id'])
        if not job:
            return None, None
        for pool in (job.active, job.backups):
            a = pool.get(ids['task_id'])
            if a is not None and a.attempt_id == ids['attempt_id'] and a.worker_id == worker_id:
                return job, a
        return None, None

    def _prepare_worker_result(self, worker_id, payload, now, timing):
        ids = self._identify(payload, ('iterations', 'compute_ms'))
        self.tick(now)
        job, a = self._match(worker_id, ids)
        if a is None:
            return _message('task.ack', **ids, status='stale')
        tile = job.tiles[a.task_id]
        values = payload['iterations']
        expected_len = tile['width'] * tile['height'] * tile.get('channels', 1)
        upper = 255 if job.kernel == CONVOLUTION else job.max_iterations
        validation_started = time.perf_counter() if timing is not None else None
        if (
            not isinstance(values, list)
            or len(values) != expected_len
            or not all(_int(v, 0, upper) for v in values)
            or not _number(payload['compute_ms'])
        ):
            # Reject malformed data without committing or releasing the lease.
            return _message('task.ack', **ids, status='rejected')
        if timing is not None:
            timing.validation_ms += (time.perf_counter() - validation_started) * 1000
        return ids, job, a, tile, values

    def on_worker_result(
        self, worker_id: str, payload: dict, now: float, *, spot_check: bool = False,
        timing: ResultTiming | None = None,
    ) -> dict:
        now = self._now(now)
        prepared = self._prepare_worker_result(worker_id, payload, now, timing)
        if isinstance(prepared, dict):
            return prepared
        _, job, _, tile, values = prepared
        checked_at = time.perf_counter()
        verified = verify_tile(job.kernel, tile, values) if spot_check else None
        return self._accept_worker_result(prepared, now, verified, checked_at, timing)

    async def on_worker_result_with_spot_check(
        self, worker_id: str, payload: dict, now: float, *, timing: ResultTiming | None = None,
        on_verifier_unavailable=None,
    ) -> dict:
        prepared = self._prepare_worker_result(worker_id, payload, self._now(now), timing)
        if isinstance(prepared, dict):
            return prepared
        ids, job, assignment, tile, values = prepared
        checked_at = time.perf_counter()
        checker = verify_tile_isolated if verify_tile is _DEFAULT_VERIFY_TILE else verify_tile
        try:
            verified = await asyncio.to_thread(checker, job.kernel, tile, values)
        except VerifierUnavailableError as exc:
            self.verifier_failures += 1
            self.last_verifier_error = str(exc)
            now = self._now()
            self.tick(now)
            if self._match(worker_id, ids)[1] is assignment:
                self._retry(job, assignment, now)
            if on_verifier_unavailable is not None:
                on_verifier_unavailable(str(exc))
            return _message('task.ack', **ids, status='stale')

        # A deadline, cancel or winning backup may invalidate this attempt while checking.
        now = self._now()
        self.tick(now)
        if self._match(worker_id, ids)[1] is not assignment:
            return _message('task.ack', **ids, status='stale')
        return self._accept_worker_result(prepared, now, verified, checked_at, timing)

    def _accept_worker_result(self, prepared, now, verified, checked_at, timing):
        ids, job, a, tile, values = prepared
        if verified is False:
            job.spot_check_failures += 1
            job.verification_status = 'verification_failed'
            if self.store is not None:
                self.store.record_spot_check_failure(job.job_id)
            return _message('task.ack', **ids, status='rejected')
        spot_check = verified is True
        if spot_check and timing is not None:
            timing.spot_check_ms += (time.perf_counter() - checked_at) * 1000
            timing.spot_check_samples += 1

        complete = len(job.committed) + 1 == len(job.tiles)
        pack_format = 'B' if job.kernel == CONVOLUTION else '<H'
        if self.store is not None:
            write_ms = self.store.commit(job.job_id, a.task_id, values, complete,
                                         pack_format=pack_format, spot_checked=spot_check)
            if timing is not None:
                timing.sqlite_tile_write_ms += write_ms
                timing.sqlite_tile_write_samples += 1
        self._write_tile(job, tile, values)
        if spot_check:
            job.spot_checked_tiles += 1
        # Detach winning attempt and any competing primary/backup for the same tile.
        for other in [job.active.get(a.task_id), job.backups.get(a.task_id)]:
            if other is not None:
                self._detach(job, other)
        job.committed.add(a.task_id)
        worker = self._workers[a.worker_id]
        worker.completed_tasks += 1
        # Coordinator-observed effective rate, including transport; not claimed CPU utilization.
        duration = now - a.assigned_at
        if duration > 0:
            rate = (tile['width'] * tile['height']) / duration
            if math.isfinite(rate):
                worker.throughput = rate if worker.throughput is None else 0.7 * worker.throughput + 0.3 * rate
        if len(job.committed) == len(job.tiles):
            self._finish(job, 'completed', now, persist=False)
        return _message('task.ack', **ids, status='committed')

    def _write_tile(self, job, tile, values):
        w = tile['width']
        channels = tile.get('channels', 1)
        row_elems = w * channels
        if job.kernel == CONVOLUTION:
            for row in range(tile['height']):
                start = ((tile['y'] + row) * job.width + tile['x']) * channels
                job.pixels[start:start + row_elems] = bytes(values[row * row_elems:(row + 1) * row_elems])
        else:
            for row in range(tile['height']):
                start = (tile['y'] + row) * job.width + tile['x']
                job.pixels[start:start + w] = array('H', values[row * w:(row + 1) * w])

    def on_worker_failed(self, worker_id: str, payload: dict, now: float) -> dict:
        now = self._now(now)
        ids = self._identify(payload, ('code',))
        if payload['code'] not in ('cancelled', 'compute_error', 'unsupported'):
            raise ValueError('invalid failure code')
        self.tick(now)
        job, a = self._match(worker_id, ids)
        if a is None:
            return _message('task.ack', **ids, status='stale')
        if payload['code'] == 'unsupported':
            worker = self._workers[worker_id]
            worker.kernels = worker.kernels - {job.kernel}
        self._retry(job, a, now)
        return _message('task.ack', **ids, status='rejected')

    def on_worker_leave(self, worker_id: str, now: float) -> None:
        now = self._now(now)
        self.tick(now)
        worker = self._workers.get(worker_id)
        if worker is None or not worker.connected:
            return
        worker.connected = False
        for assignment in list(worker.assignments.values()):
            job = self._jobs[assignment.job_id]
            if job.status in TERMINAL:
                continue
            self._retry(job, assignment, now)

    def fail_job(self, job_id: str, error: str, now: float | None = None) -> dict:
        job = self._jobs[job_id]
        ts = self._now(now)
        if job.status not in TERMINAL:
            self._finish(job, 'failed', ts, error)
        return self._snapshot(job, ts)

    def cancel_job(self, job_id: str) -> dict:
        job = self._jobs[job_id]
        now = self._now()
        if job.status not in TERMINAL:
            self._finish(job, 'cancelled', now)
        return self._snapshot(job, now)

    def get_image(self, job_id: str) -> list[int]:
        """Internal aggregation accessor; not an M1 HTTP endpoint."""
        job = self._jobs[job_id]
        if job.status != 'completed':
            raise ValueError('image not complete')
        return list(job.pixels)

    def get_result_bytes(self, job_id: str) -> bytes:
        job = self._jobs[job_id]
        if job.status != 'completed':
            raise ValueError('image not complete')
        if job.kernel == CONVOLUTION:
            return bytes(job.pixels)
        return struct.pack(f'<{len(job.pixels)}H', *job.pixels)
