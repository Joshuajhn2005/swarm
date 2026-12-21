"""Resource intelligence: physical participants, logical workers, reliability, and per-backend profiling."""

from dataclasses import dataclass, field
import math
import time


DEFAULT_PARTICIPANT_WORKER_LIMIT = 4
EMA_ALPHA = 0.30
BACKEND_SWITCH_HYSTERESIS = 1.15


def _finite_nonneg(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


@dataclass
class PerformanceProfile:
    """Measured execution profile for a single (worker, kernel, backend) tuple."""

    compute_ms_per_tile: float | None = None
    overhead_ms: float | None = None
    pixels_per_sec: float | None = None
    sample_count: int = 0
    last_sampled_at: float | None = None

    def observe(self, *, tile_count: int, pixels: int, duration_s: float,
                compute_ms: float | None, now: float) -> None:
        if tile_count < 1 or not _finite_nonneg(duration_s) or duration_s <= 0:
            return
        total_ms = duration_s * 1000.0
        rate = pixels / duration_s
        if _finite_nonneg(rate):
            self.pixels_per_sec = rate if self.pixels_per_sec is None else (
                (1.0 - EMA_ALPHA) * self.pixels_per_sec + EMA_ALPHA * rate
            )
        if _finite_nonneg(compute_ms) and 0 <= compute_ms <= total_ms * 1.05:
            per_tile = compute_ms / tile_count
            overhead = max(0.0, total_ms - compute_ms)
            self.compute_ms_per_tile = per_tile if self.compute_ms_per_tile is None else (
                (1.0 - EMA_ALPHA) * self.compute_ms_per_tile + EMA_ALPHA * per_tile
            )
            self.overhead_ms = overhead if self.overhead_ms is None else (
                (1.0 - EMA_ALPHA) * self.overhead_ms + EMA_ALPHA * overhead
            )
        else:
            approx_per_tile = total_ms / tile_count
            self.compute_ms_per_tile = approx_per_tile if self.compute_ms_per_tile is None else (
                (1.0 - EMA_ALPHA) * self.compute_ms_per_tile + EMA_ALPHA * approx_per_tile
            )
        self.sample_count += 1
        self.last_sampled_at = now

    def predicted_tile_ms(self, *, max_age_s: float | None = None, now: float | None = None) -> float | None:
        if self.compute_ms_per_tile is None:
            return None
        if max_age_s is not None and now is not None and self.last_sampled_at is not None:
            if now - self.last_sampled_at > max_age_s:
                return None
        return self.compute_ms_per_tile + (self.overhead_ms or 0.0)


@dataclass
class ParticipantRecord:
    """Represents one physical device / browser session."""

    participant_id: str
    peer: str
    worker_budget: int = DEFAULT_PARTICIPANT_WORKER_LIMIT
    active_workers: set[str] = field(default_factory=set)
    capabilities: dict = field(default_factory=dict)
    first_seen_at: float = 0.0
    last_seen_at: float = 0.0


@dataclass
class WorkerRecord:
    """Represents one logical WebSocket worker slot."""

    worker_id: str
    participant_id: str
    peer: str
    kernels: frozenset[str]
    preferred_backend: str | None = None
    protocol_caps: frozenset[str] = field(default_factory=frozenset)
    capabilities: dict = field(default_factory=dict)
    connected: bool = True
    joined_at: float = 0.0
    last_seen_at: float = 0.0
    active_tasks: int = 0
    committed_tasks: int = 0
    committed_pixels: int = 0
    failed_tasks: int = 0
    rejected_results: int = 0
    expired_leases: int = 0
    spot_check_passes: int = 0
    spot_check_failures: int = 0
    reliability_score: float = 1.0
    quarantined: bool = False
    quarantine_reason: str | None = None
    gpu_fallback_observed: bool = False


def sanitize_capabilities(raw: dict | None) -> dict:
    """Keep only verified browser-accessible capability metadata; never fabricate metrics."""
    if not isinstance(raw, dict):
        return {}
    cleaned = {}
    processors = raw.get("processors")
    if type(processors) is int and 1 <= processors <= 256:
        cleaned["processors"] = processors
    memory_gb = raw.get("memory_gb")
    if isinstance(memory_gb, (int, float)) and not isinstance(memory_gb, bool) and 0 < memory_gb <= 1024:
        cleaned["memory_gb"] = float(memory_gb)
    connection = raw.get("connection")
    if isinstance(connection, str) and connection in {"slow-2g", "2g", "3g", "4g", "wifi", "ethernet", "unknown"}:
        cleaned["connection"] = connection
    adapter = raw.get("webgpu_adapter")
    if isinstance(adapter, str) and adapter in {"available", "unavailable", "unsupported", "error"}:
        cleaned["webgpu_adapter"] = adapter
    cal = raw.get("calibration_cells_per_s")
    if _finite_nonneg(cal) and cal <= 1_000_000_000:
        cleaned["calibration_cells_per_s"] = int(cal)
    return cleaned


class ResourceManager:
    """Tracks physical participants, logical workers, reliability, budgets, and profiles."""

    def __init__(self, *, clock=time.monotonic, max_workers_per_participant: int = DEFAULT_PARTICIPANT_WORKER_LIMIT):
        self._clock = clock
        self._max_per_participant = max(1, min(16, int(max_workers_per_participant)))
        self.participants: dict[str, ParticipantRecord] = {}
        self.workers: dict[str, WorkerRecord] = {}
        self.quarantined_participants: dict[str, str] = {}
        # (worker_id, kernel, backend) -> PerformanceProfile
        self.profiles: dict[tuple[str, str, str], PerformanceProfile] = {}

    def can_accept_worker(self, participant_id: str) -> tuple[bool, str | None]:
        if participant_id in self.quarantined_participants:
            return False, "verification-failed"
        participant = self.participants.get(participant_id)
        if participant is None:
            return True, None
        if len(participant.active_workers) >= participant.worker_budget:
            return False, f"participant worker budget ({participant.worker_budget}) reached"
        return True, None

    def register_worker(
        self,
        *,
        worker_id: str,
        participant_id: str,
        peer: str,
        kernels: list[str] | frozenset[str],
        preferred_backend: str | None = None,
        capabilities: dict | None = None,
        protocol_caps: list[str] | frozenset[str] = (),
        now: float | None = None,
    ) -> WorkerRecord:
        now = self._clock() if now is None else float(now)
        clean_caps = sanitize_capabilities(capabilities)
        participant = self.participants.get(participant_id)
        if participant is None:
            budget = self._max_per_participant
            if "processors" in clean_caps:
                # Bound automatic logical slots conservatively by reported processors when available.
                budget = max(1, min(self._max_per_participant, max(2, clean_caps["processors"])))
            participant = ParticipantRecord(
                participant_id=participant_id,
                peer=peer,
                worker_budget=budget,
                capabilities=clean_caps,
                first_seen_at=now,
                last_seen_at=now,
            )
            self.participants[participant_id] = participant
        else:
            participant.last_seen_at = now
            if clean_caps:
                participant.capabilities.update(clean_caps)
        participant.active_workers.add(worker_id)

        record = WorkerRecord(
            worker_id=worker_id,
            participant_id=participant_id,
            peer=peer,
            kernels=frozenset(kernels),
            preferred_backend=preferred_backend,
            protocol_caps=frozenset(protocol_caps),
            capabilities=clean_caps,
            connected=True,
            joined_at=now,
            last_seen_at=now,
        )
        self.workers[worker_id] = record
        return record

    def disconnect_worker(self, worker_id: str, *, now: float | None = None) -> None:
        now = self._clock() if now is None else float(now)
        record = self.workers.get(worker_id)
        if record is None:
            return
        record.connected = False
        record.active_tasks = 0
        record.last_seen_at = now
        participant = self.participants.get(record.participant_id)
        if participant is not None:
            participant.active_workers.discard(worker_id)

    def touch_worker(self, worker_id: str, *, now: float | None = None) -> None:
        now = self._clock() if now is None else float(now)
        record = self.workers.get(worker_id)
        if record is not None:
            record.last_seen_at = now
            participant = self.participants.get(record.participant_id)
            if participant is not None:
                participant.last_seen_at = now

    def set_participant_budget(self, participant_id: str, budget: int) -> ParticipantRecord:
        if not isinstance(budget, int) or isinstance(budget, bool) or not 1 <= budget <= 8:
            raise ValueError("Worker budget must be between 1 and 8")
        participant = self.participants[participant_id]
        participant.worker_budget = budget
        return participant

    def record_commit(
        self,
        *,
        worker_id: str,
        kernel: str,
        backend: str,
        tile_count: int,
        pixels: int,
        duration_s: float,
        compute_ms: float | None = None,
        now: float | None = None,
        gpu_fallback: bool = False,
    ) -> None:
        now = self._clock() if now is None else float(now)
        record = self.workers.get(worker_id)
        if record is None:
            return
        record.last_seen_at = now
        record.committed_tasks += tile_count
        record.committed_pixels += pixels
        record.reliability_score = min(1.0, record.reliability_score + 0.03 * tile_count)
        if gpu_fallback and backend == "cpu" and record.preferred_backend == "webgpu":
            record.gpu_fallback_observed = True
        key = (worker_id, kernel, backend or "unreported")
        profile = self.profiles.setdefault(key, PerformanceProfile())
        profile.observe(
            tile_count=tile_count,
            pixels=pixels,
            duration_s=duration_s,
            compute_ms=compute_ms,
            now=now,
        )

    def record_failure(self, worker_id: str, reason: str = "compute_error") -> None:
        record = self.workers.get(worker_id)
        if record is None:
            return
        if reason == "expired":
            record.expired_leases += 1
            record.reliability_score = max(0.0, record.reliability_score - 0.10)
        elif reason == "rejected":
            record.rejected_results += 1
            record.reliability_score = max(0.0, record.reliability_score - 0.25)
            if record.rejected_results >= 3:
                record.quarantined = True
                record.quarantine_reason = "repeated malformed or out-of-range results"
                self.quarantined_participants[record.participant_id] = record.quarantine_reason
        else:
            record.failed_tasks += 1
            record.reliability_score = max(0.0, record.reliability_score - 0.08)

    def record_spot_check(self, worker_id: str, passed: bool, reason: str = "verification mismatch") -> None:
        record = self.workers.get(worker_id)
        if record is None:
            return
        if passed:
            record.spot_check_passes += 1
            record.reliability_score = min(1.0, record.reliability_score + 0.08)
        else:
            record.spot_check_failures += 1
            record.reliability_score = 0.0
            record.quarantined = True
            record.quarantine_reason = reason
            self.quarantined_participants[record.participant_id] = reason

    def select_backend(
        self,
        *,
        worker_id: str,
        kernel: str,
        policy: str,
        gpu_kernels: frozenset[str],
        now: float | None = None,
    ) -> str:
        """Choose CPU vs WebGPU using policy, capability, fallback history, and measured profiles."""
        if policy in ("cpu", "webgpu"):
            return policy
        record = self.workers.get(worker_id)
        if record is None or kernel not in gpu_kernels:
            return "cpu"
        if record.preferred_backend != "webgpu" or record.gpu_fallback_observed:
            return "cpu"
        now = self._clock() if now is None else float(now)
        cpu_prof = self.profiles.get((worker_id, kernel, "cpu"))
        gpu_prof = self.profiles.get((worker_id, kernel, "webgpu"))
        cpu_ms = cpu_prof.predicted_tile_ms(max_age_s=120.0, now=now) if cpu_prof else None
        gpu_ms = gpu_prof.predicted_tile_ms(max_age_s=120.0, now=now) if gpu_prof else None
        if cpu_ms is not None and gpu_ms is not None:
            # Prefer CPU if measured GPU+readback cost is materially slower than CPU.
            if gpu_ms > cpu_ms * BACKEND_SWITCH_HYSTERESIS:
                return "cpu"
        return "webgpu"

    def predicted_tile_ms(self, worker_id: str, kernel: str, backend: str | None = None,
                          now: float | None = None) -> float | None:
        now = self._clock() if now is None else float(now)
        candidates = []
        if backend is not None:
            prof = self.profiles.get((worker_id, kernel, backend))
            if prof is not None:
                pred = prof.predicted_tile_ms(max_age_s=120.0, now=now)
                if pred is not None:
                    candidates.append(pred)
        else:
            for (wid, k, _), prof in self.profiles.items():
                if wid == worker_id and k == kernel:
                    pred = prof.predicted_tile_ms(max_age_s=120.0, now=now)
                    if pred is not None:
                        candidates.append(pred)
        return min(candidates) if candidates else None

    def active_workers(self) -> list[WorkerRecord]:
        return [w for w in self.workers.values() if w.connected and not w.quarantined]

    def summary(self) -> dict:
        connected = [w for w in self.workers.values() if w.connected]
        participants_list = []
        for p in self.participants.values():
            if not p.active_workers:
                continue
            participants_list.append({
                "participant_id": p.participant_id,
                "peer": p.peer,
                "active_workers": len(p.active_workers),
                "worker_budget": p.worker_budget,
                "capabilities": dict(p.capabilities),
            })
        workers_list = []
        kernels = set()
        backends = set()
        for w in connected:
            kernels.update(w.kernels)
            if w.preferred_backend:
                backends.add(w.preferred_backend)
            worker_profiles = {}
            for (wid, k, b), prof in self.profiles.items():
                if wid == w.worker_id:
                    worker_profiles[f"{k}:{b}"] = {
                        "compute_ms_per_tile": round(prof.compute_ms_per_tile, 3) if prof.compute_ms_per_tile is not None else None,
                        "overhead_ms": round(prof.overhead_ms, 3) if prof.overhead_ms is not None else None,
                        "pixels_per_sec": round(prof.pixels_per_sec, 1) if prof.pixels_per_sec is not None else None,
                        "samples": prof.sample_count,
                    }
            workers_list.append({
                "worker_id": w.worker_id,
                "participant_id": w.participant_id,
                "peer": w.peer,
                "kernels": sorted(w.kernels),
                "preferred_backend": w.preferred_backend,
                "capabilities": dict(w.capabilities),
                "protocol_caps": sorted(w.protocol_caps),
                "reliability_score": round(w.reliability_score, 3),
                "quarantined": w.quarantined,
                "committed_tasks": w.committed_tasks,
                "committed_pixels": w.committed_pixels,
                "spot_check_passes": w.spot_check_passes,
                "spot_check_failures": w.spot_check_failures,
                "profiles": worker_profiles,
            })
        return {
            "telemetry_note": "Browser capabilities are self-reported via standard Web APIs; utilization and temperature are unavailable.",
            "connected_workers": len(connected),
            "healthy_workers": sum(1 for w in connected if not w.quarantined),
            "active_participants": len(participants_list),
            "supported_kernels": sorted(kernels),
            "declared_backends": sorted(backends),
            "participants": participants_list,
            "workers": workers_list,
        }
