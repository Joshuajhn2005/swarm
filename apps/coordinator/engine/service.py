"""M1 synchronous, in-memory engine. Transport must serialize calls.

Only mandelbrot.v1 and one active job/slot are supported. No sockets or
persistence. The coordinator and injected clock must share a monotonic timebase.
"""
from array import array
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
import time
from uuid import uuid4

KERNEL = 'mandelbrot.v1'
TERMINAL = {'completed', 'cancelled', 'failed'}


def _int(value, lo, hi):
    return type(value) is int and lo <= value <= hi


def _id(value):
    return isinstance(value, str) and 1 <= len(value) <= 128


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _message(kind, **payload):
    return {'v': 1, 'type': kind, 'payload': payload}


@dataclass(frozen=True)
class Assignment:
    job_id: str
    task_id: str
    worker_id: str
    attempt_id: str
    deadline: float
    assigned_at: float


@dataclass
class Job:
    job_id: str
    width: int
    height: int
    max_iterations: int
    created_at: str
    created_mono: float
    tiles: dict
    pending: deque
    pixels: array
    status: str = 'queued'
    attempts: dict = field(default_factory=dict)
    active: dict = field(default_factory=dict)
    committed: set = field(default_factory=set)
    finished_mono: float | None = None
    error: str | None = None


@dataclass
class Worker:
    kernels: frozenset
    connected: bool = True
    assignment: Assignment | None = None
    completed_tasks: int = 0
    throughput: float | None = None


class EngineService:
    """Engine port per integration-contract-v1.md; single serialized caller."""
    def __init__(self, *, clock=time.monotonic, lease_ms=30000, max_attempts=3):
        if not _int(lease_ms, 1, 3600000) or not _int(max_attempts, 1, 100):
            raise ValueError('invalid lease or attempt limit')
        self._clock = clock
        self._lease_ms = lease_ms
        self._max_attempts = max_attempts
        self._jobs = {}
        self._workers = {}
        self._active_job = None

    def _now(self, now=None):
        value = self._clock() if now is None else now
        if not _number(value):
            raise ValueError('invalid monotonic time')
        return float(value)

    def _snapshot(self, job, now):
        end = job.finished_mono if job.finished_mono is not None else now
        return dict(job_id=job.job_id, kernel=KERNEL, status=job.status,
                    total_tasks=len(job.tiles), committed_tasks=len(job.committed),
                    created_at=job.created_at,
                    elapsed_ms=max(0, int((end-job.created_mono)*1000)), error=job.error)

    def create_job(self, input: dict) -> dict:
        if not isinstance(input, dict) or set(input) != {'kernel','image_width','image_height','max_iterations'}:
            raise ValueError('invalid job fields')
        w, h, m = input['image_width'], input['image_height'], input['max_iterations']
        if input['kernel'] != KERNEL or not _int(w,1,2048) or not _int(h,1,2048) or not _int(m,1,4096):
            raise ValueError('invalid job parameters')
        if self._active_job is not None:
            raise ValueError('one active job allowed')
        now = self._now()
        jid = uuid4().hex
        tiles = {}
        for y in range(0,h,64):
            for x in range(0,w,64):
                tid = f'{jid}:{x}:{y}'
                tiles[tid] = dict(image_width=w,image_height=h,x=x,y=y,
                                  width=min(64,w-x),height=min(64,h-y),max_iterations=m)
        job = Job(jid,w,h,m,datetime.now(timezone.utc).isoformat(),now,tiles,
                  deque(tiles),array('H',[0])*(w*h))
        self._jobs[jid] = job
        self._active_job = jid
        return self._snapshot(job,now)

    def get_job(self, job_id: str) -> dict:
        return self._snapshot(self._jobs[job_id],self._now())

    def list_jobs(self) -> list[dict]:
        now = self._now()
        return [self._snapshot(job,now) for job in self._jobs.values()]

    def list_workers(self) -> list[dict]:
        return [dict(worker_id=wid,status=('disconnected' if not w.connected else
                    'computing' if w.assignment else 'connected'),slots=1,
                    completed_tasks=w.completed_tasks,throughput_pixels_per_s=w.throughput)
                for wid,w in self._workers.items()]

    def on_worker_join(self, worker_id: str, kernels: list[str], slots: int) -> None:
        if not _id(worker_id) or not _int(slots,1,4) or not isinstance(kernels,list) or not 1 <= len(kernels) <= 16 or not all(_id(k) for k in kernels):
            raise ValueError('invalid worker registration')
        if worker_id in self._workers and self._workers[worker_id].connected:
            raise ValueError('worker already connected')
        self._workers[worker_id] = Worker(frozenset(kernels))

    def _detach(self, job, assignment):
        del job.active[assignment.task_id]
        worker = self._workers[assignment.worker_id]
        if worker.assignment == assignment:
            worker.assignment = None

    def _finish(self, job, status, now, error=None):
        for a in list(job.active.values()):
            self._detach(job,a)
        job.pending.clear()
        job.status, job.finished_mono, job.error = status, now, error
        if self._active_job == job.job_id:
            self._active_job = None

    def _retry(self, job, assignment, now):
        self._detach(job,assignment)
        tid = assignment.task_id
        if job.attempts[tid] >= self._max_attempts:
            self._finish(job,'failed',now,'task retry budget exhausted')
        else:
            job.pending.append(tid)

    def tick(self, now: float) -> None:
        now = self._now(now)
        if self._active_job is None:
            return
        job = self._jobs[self._active_job]
        for a in list(job.active.values()):
            if job.status in TERMINAL:
                break
            if now >= a.deadline:
                self._retry(job,a,now)

    def on_worker_ready(self, worker_id: str, free_slots: int, now: float) -> dict:
        now = self._now(now)
        worker = self._workers.get(worker_id)
        if worker is None or not worker.connected or not _int(free_slots,1,1):
            raise ValueError('invalid ready or disconnected worker')
        self.tick(now)
        if worker.assignment is not None:
            raise ValueError('worker already has an active assignment')
        job = self._jobs.get(self._active_job)
        if job is None or not job.pending or KERNEL not in worker.kernels:
            return _message('worker.idle',retry_after_ms=500)
        tid = job.pending.popleft()
        job.attempts[tid] = job.attempts.get(tid,0)+1
        a = Assignment(job.job_id,tid,worker_id,uuid4().hex,now+self._lease_ms/1000,now)
        job.active[tid] = worker.assignment = a
        job.status = 'running'
        return _message('task.assign',job_id=job.job_id,task_id=tid,attempt_id=a.attempt_id,
                        kernel=KERNEL,lease_ms=self._lease_ms,input=dict(job.tiles[tid]))

    def _identify(self, payload, fields):
        if not isinstance(payload,dict) or set(payload) != set(fields) | {'job_id','task_id','attempt_id'}:
            raise ValueError('invalid task response fields')
        ids = {k:payload[k] for k in ('job_id','task_id','attempt_id')}
        if not all(_id(v) for v in ids.values()):
            raise ValueError('invalid task response IDs')
        return ids

    def _match(self, worker_id, ids):
        job = self._jobs.get(ids['job_id'])
        a = job.active.get(ids['task_id']) if job else None
        if a is None or a.attempt_id != ids['attempt_id'] or a.worker_id != worker_id:
            return None,None
        return job,a

    def on_worker_result(self, worker_id: str, payload: dict, now: float) -> dict:
        now = self._now(now)
        ids = self._identify(payload, ('iterations','compute_ms'))
        self.tick(now)
        job,a = self._match(worker_id,ids)
        if a is None:
            return _message('task.ack',**ids,status='stale')
        tile = job.tiles[a.task_id]
        values = payload['iterations']
        if not isinstance(values,list) or len(values) != tile['width']*tile['height'] or not all(_int(v,0,job.max_iterations) for v in values) or not _number(payload['compute_ms']):
            # Reject malformed data without committing or releasing the lease.
            return _message('task.ack',**ids,status='rejected')
        w = tile['width']
        for row in range(tile['height']):
            start = (tile['y']+row)*job.width+tile['x']
            job.pixels[start:start+w] = array('H',values[row*w:(row+1)*w])
        self._detach(job,a)
        job.committed.add(a.task_id)
        worker = self._workers[worker_id]
        worker.completed_tasks += 1
        # Coordinator-observed effective rate, including transport; not claimed CPU utilization.
        duration = now-a.assigned_at
        if duration > 0:
            rate = len(values)/duration
            if math.isfinite(rate):
                worker.throughput = rate if worker.throughput is None else 0.7*worker.throughput+0.3*rate
        if len(job.committed) == len(job.tiles):
            self._finish(job,'completed',now)
        return _message('task.ack',**ids,status='committed')

    def on_worker_failed(self, worker_id: str, payload: dict, now: float) -> dict:
        now = self._now(now)
        ids = self._identify(payload, ('code',))
        if payload['code'] not in ('cancelled','compute_error','unsupported'):
            raise ValueError('invalid failure code')
        self.tick(now)
        job,a = self._match(worker_id,ids)
        if a is None:
            return _message('task.ack',**ids,status='stale')
        if payload['code'] == 'unsupported':
            worker = self._workers[worker_id]
            worker.kernels = worker.kernels - {KERNEL}
        self._retry(job,a,now)
        return _message('task.ack',**ids,status='rejected')

    def on_worker_leave(self, worker_id: str, now: float) -> None:
        now = self._now(now)
        self.tick(now)
        worker = self._workers.get(worker_id)
        if worker is None or not worker.connected:
            return
        worker.connected = False
        if worker.assignment:
            a = worker.assignment
            self._retry(self._jobs[a.job_id],a,now)

    def cancel_job(self, job_id: str) -> dict:
        job = self._jobs[job_id]
        now = self._now()
        if job.status not in TERMINAL:
            self._finish(job,'cancelled',now)
        return self._snapshot(job,now)

    def get_image(self, job_id: str) -> list[int]:
        """Internal aggregation accessor; not an M1 HTTP endpoint."""
        job = self._jobs[job_id]
        if job.status != 'completed':
            raise ValueError('image not complete')
        return list(job.pixels)
