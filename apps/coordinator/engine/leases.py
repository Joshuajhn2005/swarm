"""Single-threaded M0 lease skeleton; not production scheduler or persistence."""
from dataclasses import dataclass
from uuid import uuid4

@dataclass(frozen=True)
class Lease:
    task_id: str
    worker_id: str
    attempt_id: str
    deadline: float

class LeaseQueue:
    def __init__(self, task_ids):
        self.pending = list(dict.fromkeys(task_ids))
        self.active = {}
        self.done = set()

    def expire(self, now):
        for task_id, lease in list(self.active.items()):
            if now >= lease.deadline:
                del self.active[task_id]
                self.pending.append(task_id)

    def claim(self, worker_id, now, ttl=30):
        if ttl <= 0:
            raise ValueError("ttl must be positive")
        self.expire(now)
        if not self.pending:
            return None
        task_id = self.pending.pop(0)
        lease = Lease(task_id, worker_id, uuid4().hex, now + ttl)
        self.active[task_id] = lease
        return lease

    def commit(self, lease, now):
        self.expire(now)
        if self.active.get(lease.task_id) != lease:
            return False
        del self.active[lease.task_id]
        self.done.add(lease.task_id)
        return True
