"""Intelligent heterogeneous scheduler for adaptive batching, reliability weighting, and straggler recovery."""

import math
from statistics import median

MAX_BATCH = 4
TARGET_SECONDS = 0.040
MAX_REMOTE_COMPUTE = 0.160
MAX_TIMING_AGE_SECONDS = 30
STRAGGLER_FACTOR = 2.5
MIN_STRAGGLER_SECONDS = 3.0


class HeterogeneousScheduler:
    """Performance-aware, reliability-weighted scheduler with hysteresis and straggler detection."""

    def __init__(self, mode: str = "adaptive"):
        self.mode = mode
        self.seconds_per_tile: dict[str, float] = {}
        self.relay_timings: dict[str, tuple[float, float]] = {}
        self.parked: set[str] = set()
        self.last_sample: dict[str, float] = {}
        self.reliability: dict[str, float] = {}
        self.quarantined: set[str] = set()

    def seed_from(self, previous, worker_ids, now):
        """Carry recent observations into an identical adaptive job."""
        for worker_id in worker_ids:
            sampled_at = previous.last_sample.get(worker_id)
            if sampled_at is None or not 0 <= now - sampled_at <= MAX_TIMING_AGE_SECONDS:
                continue
            self.seconds_per_tile[worker_id] = previous.seconds_per_tile[worker_id]
            self.last_sample[worker_id] = sampled_at
            if worker_id in previous.relay_timings:
                self.relay_timings[worker_id] = previous.relay_timings[worker_id]
            if hasattr(previous, "reliability") and worker_id in previous.reliability:
                self.reliability[worker_id] = previous.reliability[worker_id]

    def forget(self, worker_id):
        self.seconds_per_tile.pop(worker_id, None)
        self.relay_timings.pop(worker_id, None)
        self.last_sample.pop(worker_id, None)
        self.reliability.pop(worker_id, None)
        self.quarantined.discard(worker_id)
        self.parked.discard(worker_id)

    def set_reliability(self, worker_id: str, score: float, quarantined: bool = False) -> None:
        self.reliability[worker_id] = max(0.0, min(1.0, float(score)))
        if quarantined:
            self.quarantined.add(worker_id)
        else:
            self.quarantined.discard(worker_id)

    def eligible(self, workers, pending):
        """Park extra slots near the queue tail, keeping one slot per device/backend."""
        healthy_workers = {
            wid: group for wid, group in workers.items()
            if wid not in self.quarantined
        }
        if self.mode != "adaptive":
            return set(healthy_workers)
        groups = set()
        allowed = set()
        self.parked.intersection_update(healthy_workers)
        # Prioritize higher-reliability / faster primary slots when picking each group's primary.
        ordered = sorted(
            healthy_workers.items(),
            key=lambda item: (
                -self.reliability.get(item[0], 1.0),
                self.seconds_per_tile.get(item[0], float("inf")),
                item[0],
            ),
        )
        for worker_id, group in ordered:
            primary = group not in groups
            groups.add(group)
            threshold = (3 if worker_id in self.parked else 2) * len(healthy_workers)
            if primary or pending > threshold:
                self.parked.discard(worker_id)
                allowed.add(worker_id)
            else:
                self.parked.add(worker_id)
        return allowed

    def limit(self, worker_id, pending, workers):
        if self.mode == "single":
            return 1
        if self.mode == "fixed":
            return MAX_BATCH
        estimate = self.seconds_per_tile.get(worker_id)
        preferred = 1 if estimate is None else max(1, math.floor(TARGET_SECONDS / estimate))
        if worker_id in self.relay_timings:
            compute, overhead = self.relay_timings[worker_id]
            # Amortize one round trip while bounding predicted compute time.
            budget = min(MAX_REMOTE_COMPUTE, max(TARGET_SECONDS, overhead))
            preferred = max(1, math.floor(budget / max(compute, 0.001)))
            if workers > 1 and pending <= MAX_BATCH * workers:
                preferred = 1
        # Scale down batching if worker reliability degraded below 0.7.
        score = self.reliability.get(worker_id, 1.0)
        if score < 0.7:
            preferred = max(1, min(preferred, 1 if score < 0.4 else 2))
        # Keep work available for peers near the end of the queue.
        fair_share = math.ceil(pending / max(1, workers))
        return max(1, min(MAX_BATCH, preferred, fair_share))

    def observe(self, worker_id, count, duration, *, relay_compute=None, sampled_at=None):
        if self.mode != "adaptive" or count < 1 or not math.isfinite(duration) or duration <= 0:
            return
        sample = duration / count
        previous = self.seconds_per_tile.get(worker_id, sample)
        self.seconds_per_tile[worker_id] = 0.7 * previous + 0.3 * sample
        if sampled_at is not None:
            self.last_sample[worker_id] = sampled_at
        if relay_compute is None:
            return
        if not 0 <= relay_compute <= duration:
            self.relay_timings.pop(worker_id, None)
            return
        compute = relay_compute / count
        overhead = duration - relay_compute
        old_compute, old_overhead = self.relay_timings.get(worker_id, (compute, overhead))
        self.relay_timings[worker_id] = (
            0.7 * old_compute + 0.3 * compute,
            0.7 * old_overhead + 0.3 * overhead,
        )

    def straggler_threshold(self) -> float:
        """Estimate when an active task is slow enough to warrant speculative backup."""
        if not self.seconds_per_tile:
            return float("inf")
        typical = median(self.seconds_per_tile.values())
        return max(MIN_STRAGGLER_SECONDS, typical * STRAGGLER_FACTOR)

    def detect_stragglers(self, assignments, now: float) -> list:
        """Identify active assignments exceeding straggler threshold."""
        if self.mode != "adaptive" or not self.seconds_per_tile:
            return []
        threshold = self.straggler_threshold()
        if not math.isfinite(threshold):
            return []
        return [
            a for a in assignments
            if (now - a.assigned_at) >= threshold
        ]
