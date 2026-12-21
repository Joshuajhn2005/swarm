"""Batch sizing and heterogeneous scheduling compatibility wrapper."""

from apps.coordinator.engine.scheduler import (
    HeterogeneousScheduler as BatchScheduler,
    MAX_BATCH,
    MAX_REMOTE_COMPUTE,
    MAX_TIMING_AGE_SECONDS,
    TARGET_SECONDS,
)

__all__ = [
    "BatchScheduler",
    "MAX_BATCH",
    "MAX_REMOTE_COMPUTE",
    "MAX_TIMING_AGE_SECONDS",
    "TARGET_SECONDS",
]
