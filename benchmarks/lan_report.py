"""Measurements for a single LAN probe run. Addresses stay in memory."""

from math import isfinite

from apps.coordinator.engine.verification import (
    MONTE_CARLO_REFERENCES,
    REFERENCES,
    classify_verification,
)


class LanReport:
    def __init__(self):
        self.peers = {}
        self.workers = {}
        self.settings = None
        self.digest = None
        self.pixels = 0
        self.restored_pixels = 0
        self.kernel = "mandelbrot.v1"
        self.pi_estimate = None
        self.scheduling = "single"
        self.backend_policy = "auto"
        self.was_paused = False
        self.archive_failed = False
        self.initial_workers = set()
        self.width = None
        self.height = None
        self.channels = 1
        self.total_tiles = 0
        self.spot_checked_tiles = 0
        self.spot_check_failures = 0

    def register(self, worker_id, address, local, committed, *, peer=None, participant_id=None,
                 backend=None):
        if peer is None:
            if local:
                peer = "host"
            elif address:
                peer = self.peers.setdefault(address, f"remote-{len(self.peers) + 1}")
            else:
                peer = "unknown"
        self.workers[worker_id] = {
            "participant_id": participant_id or worker_id,
            "peer": peer,
            "committed_at_join": committed,
            "committed_pixels": 0,
            "dispatches_by_size": {},
            "preferred_backend": backend,
            "tiles_by_backend": {},
        }

    def record_dispatch(self, worker_id, count):
        self.workers[worker_id]["last_batch_size"] = count
        sizes = self.workers[worker_id]["dispatches_by_size"]
        sizes[count] = sizes.get(count, 0) + 1

    def commit(self, worker_id, count):
        self.workers[worker_id]["committed_pixels"] += count
        self.pixels += count

    def record_timing(self, worker_id, *, in_flight_ms, result_processing_ms,
                      compute_ms, between_assignments_ms, protocol_decode_ms=0.0, result_timing=None):
        timing = self.workers[worker_id].setdefault("timing", {
            "completed_dispatches": 0,
            "compute_samples": 0,
            "between_assignments_samples": 0,
            "in_flight_ms": 0.0,
            "result_processing_ms": 0.0,
            "reported_compute_ms": 0.0,
            "non_compute_in_flight_ms": 0.0,
            "between_assignments_ms": 0.0,
        })
        timing["completed_dispatches"] += 1
        timing["in_flight_ms"] += in_flight_ms
        timing["result_processing_ms"] += result_processing_ms
        if result_timing is not None:
            for name, value in (
                ("protocol_decode_ms", protocol_decode_ms),
                ("result_validation_ms", result_timing.validation_ms),
                ("spot_check_ms", result_timing.spot_check_ms),
                ("spot_check_samples", result_timing.spot_check_samples),
                ("sqlite_tile_write_ms", result_timing.sqlite_tile_write_ms),
                ("sqlite_tile_write_samples", result_timing.sqlite_tile_write_samples),
            ):
                timing[name] = timing.get(name, 0) + value
        if isfinite(compute_ms) and 0 <= compute_ms <= in_flight_ms:
            timing["compute_samples"] += 1
            timing["reported_compute_ms"] += compute_ms
            timing["non_compute_in_flight_ms"] += in_flight_ms - compute_ms
        if between_assignments_ms is not None:
            timing["between_assignments_samples"] += 1
            timing["between_assignments_ms"] += between_assignments_ms

    def snapshot(self, elapsed):
        if self.settings is None:
            return None
        size, iterations = self.settings
        references = (
            REFERENCES if self.kernel == "mandelbrot.v1"
            else MONTE_CARLO_REFERENCES if self.kernel == "monte-carlo.v1"
            else {}
        )
        reference = references.get(self.settings) if (self.width is None or self.width == self.height) else None
        contributors = [w for w in self.workers.values() if w["committed_pixels"]]
        peers = {w["peer"] for w in contributors}
        verification_status = classify_verification(
            digest=self.digest,
            reference_digest=reference,
            spot_checked_tiles=self.spot_checked_tiles,
            spot_check_failures=self.spot_check_failures,
            total_tiles=self.total_tiles,
        )
        return {
            "size": size,
            "width": self.width or size,
            "height": self.height or size,
            "channels": self.channels,
            "kernel": self.kernel,
            "estimate_pi": self.pi_estimate,
            "restored_pixels": self.restored_pixels,
            "iterations": iterations,
            "scheduling": self.scheduling,
            "backend_policy": self.backend_policy,
            "was_paused": self.was_paused,
            "archive_failed": self.archive_failed,
            "initial_workers": sorted(self.initial_workers),
            "sha256": self.digest,
            "reference_sha256": reference,
            "matches_reference": (
                self.digest == reference if self.digest and reference else None
            ),
            "verification_status": verification_status,
            "spot_checked_tiles": self.spot_checked_tiles,
            "spot_check_failures": self.spot_check_failures,
            "committed_pixels": self.pixels,
            "pixels_per_second": self.pixels / elapsed if elapsed and self.digest else None,
            "host_contributed": "host" in peers,
            "internet_contributed": "internet-1" in peers,
            "remote_contributing_addresses": len(peers - {"unknown", "host", "internet-1"}),
            "late_contributor": any(
                (w["committed_at_join"] or 0) > 0 for w in contributors
            ),
        }
