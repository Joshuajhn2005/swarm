"""Structured observability, correlation events, and privacy-preserving diagnostics."""

from collections import deque
from datetime import datetime, timezone
import json
import logging
import time

from apps.coordinator.engine.security import redact_secrets


class EventRingBuffer:
    """Bounded in-memory structured event stream with automatic secret redaction."""

    def __init__(self, maxlen: int = 500, *, secrets_provider=lambda: ()):
        self._events: deque[dict] = deque(maxlen=maxlen)
        self._secrets_provider = secrets_provider
        self._logger = logging.getLogger("swarm.coordinator")

    def emit(self, event_type: str, *, level: str = "INFO", message: str = "", **fields) -> dict:
        clean_fields = {}
        for key, value in fields.items():
            if value is None:
                continue
            if isinstance(value, str):
                clean_fields[key] = redact_secrets(value, self._secrets_provider)
            else:
                clean_fields[key] = value
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": level,
            "event": event_type,
            "message": redact_secrets(message, self._secrets_provider) if message else event_type,
            **clean_fields,
        }
        self._events.appendleft(record)
        log_fn = getattr(self._logger, level.lower(), self._logger.info)
        if self._logger.handlers:
            log_fn(json.dumps(record, default=str))
        return record

    def recent(self, limit: int = 100, *, event_type: str | None = None, job_id: str | None = None) -> list[dict]:
        items = []
        for item in self._events:
            if event_type and item.get("event") != event_type:
                continue
            if job_id and item.get("job_id") != job_id:
                continue
            items.append(item)
            if len(items) >= limit:
                break
        return items


def database_health(store, *, include_counts: bool = True) -> dict:
    if store is None:
        return {"configured": False, "status": "memory_only", "ok": True}
    start = time.perf_counter()
    try:
        with store.connect() as db:
            row = db.execute("SELECT 1").fetchone()
            counts = {}
            if include_counts:
                counts["jobs_stored"] = db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
                counts["results_stored"] = db.execute("SELECT COUNT(*) FROM job_results").fetchone()[0]
        latency_ms = round((time.perf_counter() - start) * 1000.0, 3)
        return {
            "configured": True,
            "status": "healthy" if row and row[0] == 1 else "degraded",
            "ok": bool(row and row[0] == 1),
            "latency_ms": latency_ms,
            **counts,
        }
    except Exception as exc:
        return {
            "configured": True,
            "status": "error",
            "ok": False,
            "error": type(exc).__name__,
        }


def build_diagnostics(*, engine, resources, event_log: EventRingBuffer, started_at: float) -> dict:
    """Export privacy-preserving diagnostics without credentials or peer IPs."""
    db_info = database_health(engine.store)
    jobs = engine.list_jobs()
    queue_depth = sum(1 for j in jobs if j["status"] == "queued")
    active = sum(1 for j in jobs if j["status"] == "running")
    pool = resources.summary()
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "uptime_seconds": round(max(0.0, time.monotonic() - started_at), 2),
        "database": db_info,
        "queue": {
            "queued_jobs": queue_depth,
            "running_jobs": active,
            "total_tracked_jobs": len(jobs),
        },
        "resources": {
            "connected_workers": pool["connected_workers"],
            "healthy_workers": pool["healthy_workers"],
            "active_participants": pool["active_participants"],
            "supported_kernels": pool["supported_kernels"],
            "declared_backends": pool["declared_backends"],
            "workers": [
                {
                    "worker_id": w["worker_id"][:8],
                    "participant_id": w["participant_id"][:8],
                    "peer_class": "host" if w["peer"] == "host" else ("relay" if w["peer"] == "internet-1" else "lan"),
                    "preferred_backend": w["preferred_backend"],
                    "reliability_score": w["reliability_score"],
                    "quarantined": w["quarantined"],
                    "committed_tasks": w["committed_tasks"],
                    "spot_check_passes": w["spot_check_passes"],
                    "spot_check_failures": w["spot_check_failures"],
                }
                for w in pool["workers"]
            ],
        },
        "recent_events": event_log.recent(limit=100),
    }
