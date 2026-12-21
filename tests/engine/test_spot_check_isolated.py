"""Regression tests for GIL-free subprocess spot-check verification."""

import asyncio
import json
import subprocess
import sys
import time

import pytest

from apps.coordinator.engine import service as engine_service
from apps.coordinator.engine import verification
from apps.coordinator.engine.verification import (
    MONTE_CARLO_REFERENCES,
    VerifierUnavailableError,
    _xorshift32,
    reference_monte_carlo_tile,
    shutdown_verifier,
    verify_tile_isolated,
)


def _unoptimized_mc_tile(tile: dict) -> list[int]:
    W = tile["image_width"]
    x0, y0 = tile["x"], tile["y"]
    w, h = tile["width"], tile["height"]
    samples = tile["max_iterations"]
    out = []
    for row in range(h):
        for col in range(w):
            cell = (y0 + row) * W + x0 + col
            state = ((cell + 1) * 0x9E3779B9) & 0xFFFFFFFF
            hits = 0
            for _ in range(samples):
                state = _xorshift32(state)
                a = state >> 16
                state = _xorshift32(state)
                b = state >> 16
                if a * a + b * b < 4294967296:
                    hits += 1
            out.append(hits)
    return out


def test_inlined_monte_carlo_matches_reference_exactly():
    tile = {"image_width": 64, "image_height": 64, "x": 16, "y": 8, "width": 8, "height": 8, "max_iterations": 128}
    assert reference_monte_carlo_tile(tile) == _unoptimized_mc_tile(tile)


def test_verify_tile_isolated_accepts_valid_and_rejects_tampered():
    tile = {"image_width": 64, "image_height": 64, "x": 0, "y": 0, "width": 8, "height": 8, "max_iterations": 64}
    expected = reference_monte_carlo_tile(tile)
    tampered = list(expected)
    tampered[0] ^= 1
    try:
        assert verify_tile_isolated("monte-carlo.v1", tile, expected) is True
        assert verify_tile_isolated("monte-carlo.v1", tile, tampered) is False
    finally:
        shutdown_verifier()


def test_event_loop_stays_responsive_during_isolated_spot_check():
    tile = {"image_width": 256, "image_height": 256, "x": 0, "y": 0, "width": 64, "height": 64, "max_iterations": 512}
    # Compute expected in subprocess-safe helper
    expected = reference_monte_carlo_tile(tile)

    async def scenario() -> float:
        max_lag_ms = 0.0
        task = asyncio.create_task(asyncio.to_thread(verify_tile_isolated, "monte-carlo.v1", tile, expected))
        while not task.done():
            t0 = time.perf_counter()
            await asyncio.sleep(0.02)
            lag_ms = (time.perf_counter() - t0 - 0.02) * 1000.0
            if lag_ms > max_lag_ms:
                max_lag_ms = lag_ms
        assert await task is True
        return max_lag_ms

    try:
        max_lag = asyncio.run(scenario())
        assert max_lag < 250.0, f"Event loop stalled for {max_lag:.1f} ms during isolated spot_check"
    finally:
        shutdown_verifier()


@pytest.mark.parametrize("value_count", [64, 65_536])
def test_hung_verifier_times_out_kills_process_and_restarts(value_count):
    tile = {"image_width": 64, "image_height": 64, "x": 0, "y": 0, "width": 8, "height": 8, "max_iterations": 64}
    expected = reference_monte_carlo_tile(tile)
    shutdown_verifier()
    # Replace global verifier with a subprocess that hangs forever without replying
    hung_proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    verification._VERIFIER_PROC = hung_proc
    try:
        with pytest.raises(VerifierUnavailableError, match="timed out"):
            verify_tile_isolated("monte-carlo.v1", tile, [0] * value_count, timeout=0.25)
        assert hung_proc.poll() is not None, "Hung verifier subprocess should be killed"
        assert verification._VERIFIER_PROC is None
        # Next check must automatically start a fresh verifier and succeed
        assert verify_tile_isolated("monte-carlo.v1", tile, expected, timeout=5.0) is True
    finally:
        shutdown_verifier()


def test_crashed_verifier_raises_unavailable_and_restarts():
    tile = {"image_width": 64, "image_height": 64, "x": 0, "y": 0, "width": 8, "height": 8, "max_iterations": 64}
    expected = reference_monte_carlo_tile(tile)
    shutdown_verifier()
    dead_proc = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.exit(2)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    verification._VERIFIER_PROC = dead_proc
    dead_proc.wait(timeout=5)
    try:
        # Even a pre-exited process should be cleanly replaced and succeed
        assert verify_tile_isolated("monte-carlo.v1", tile, expected, timeout=5.0) is True
        # Now simulate a mid-request EOF crash
        shutdown_verifier()
        eof_proc = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.readline(); sys.exit(3)"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        verification._VERIFIER_PROC = eof_proc
        with pytest.raises(VerifierUnavailableError):
            verify_tile_isolated("monte-carlo.v1", tile, expected, timeout=5.0)
        assert verification._VERIFIER_PROC is None
        assert verify_tile_isolated("monte-carlo.v1", tile, expected, timeout=5.0) is True
    finally:
        shutdown_verifier()


@pytest.mark.parametrize("response", [{"ok": None, "error": "boom"}, {"ok": "false", "error": "boom"}])
def test_internal_verifier_error_does_not_return_false(response):
    tile = {"image_width": 64, "image_height": 64, "x": 0, "y": 0, "width": 8, "height": 8, "max_iterations": 64}
    expected = reference_monte_carlo_tile(tile)
    shutdown_verifier()
    err_proc = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.readline(); print(sys.argv[1], flush=True)", json.dumps(response)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    verification._VERIFIER_PROC = err_proc
    try:
        with pytest.raises(VerifierUnavailableError, match="boom"):
            verify_tile_isolated("monte-carlo.v1", tile, expected, timeout=5.0)
    finally:
        shutdown_verifier()


from tests.engine.test_queue_transitions import isolated_probe  # noqa: F401


def test_verifier_unavailable_retries_tile_keeps_reliability_and_finishes_next_job(isolated_probe, monkeypatch):
    from tests.engine.test_queue_transitions import HEADERS, _join, _ready
    from benchmarks import lan_probe as probe

    host, store, events = isolated_probe
    calls = {"n": 0}
    real_verify = verification.verify_tile

    def flaky_verifier(kernel, tile, values):
        calls["n"] += 1
        if calls["n"] == 1:
            raise VerifierUnavailableError("simulated verifier hang")
        return real_verify(kernel, tile, values)

    monkeypatch.setattr(engine_service, "verify_tile", flaky_verifier)
    with host.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        worker_id = _join(ws)
        # Job 1: first spot check fails due to coordinator verifier outage, retry succeeds
        j1 = host.post("/api/v1/jobs", json={
            "kernel": "monte-carlo.v1", "size": 64, "iterations": 64,
            "verify": "spot_check", "scheduling": "single",
        })
        assert j1.status_code == 201
        job1_id = j1.json()["job_id"]

        task1 = _ready(ws, worker_id)["payload"]
        ws.send_json(probe.message(
            "task.result", **{k: task1[k] for k in probe.TASK_IDS},
            iterations=reference_monte_carlo_tile(task1["input"]), compute_ms=1.0, backend="cpu",
        ))
        ack1 = ws.receive_json()
        assert ack1["type"] == "task.ack"
        assert ack1["payload"]["status"] == "stale"

        # Retry attempt on the same healthy worker
        task2 = _ready(ws, worker_id)["payload"]
        assert task2["task_id"] == task1["task_id"]
        assert task2["attempt_id"] != task1["attempt_id"]
        ws.send_json(probe.message(
            "task.result", **{k: task2[k] for k in probe.TASK_IDS},
            iterations=reference_monte_carlo_tile(task2["input"]), compute_ms=1.0, backend="cpu",
        ))
        ack2 = ws.receive_json()
        assert ack2["type"] == "task.ack"
        assert ack2["payload"]["status"] == "committed"

        # Verify Job 1 completed, matched reference, single tile row, and worker kept full reliability
        s1 = host.get(f"/api/v1/jobs/{job1_id}").json()
        assert s1["job"]["status"] == "completed"
        assert s1["job"]["spot_check_failures"] == 0
        assert s1["job"]["spot_checked_tiles"] == 1
        assert s1["report"]["verification_status"] == "reference_matched"
        res1 = host.get(f"/api/v1/jobs/{job1_id}/result")
        import hashlib
        assert hashlib.sha256(res1.content).hexdigest() == MONTE_CARLO_REFERENCES[(64, 64)]

        # Worker reliability must remain 1.0 and not quarantined
        resources = host.get("/api/v1/resources").json()
        w = next(x for x in resources["workers"] if x["worker_id"] == worker_id)
        assert w["reliability_score"] == 1.0
        assert w["quarantined"] is False
        assert w["spot_check_failures"] == 0
        assert any(
            ev["event"] == "coordinator.verifier_unavailable"
            for ev in events.recent(event_type="coordinator.verifier_unavailable")
        )

        # SQLite must contain exactly 1 committed tile row (no duplicate commit)
        with store.connect() as db:
            row_count, attempts = db.execute(
                "SELECT COUNT(*), MAX(attempts) FROM tiles WHERE job_id = ?", (job1_id,)
            ).fetchone()
        assert row_count == 1
        assert attempts == 2

        # Job 2 must immediately finish cleanly on the same healthy worker
        j2 = host.post("/api/v1/jobs", json={
            "kernel": "monte-carlo.v1", "size": 64, "iterations": 64,
            "verify": "spot_check", "scheduling": "single",
        })
        assert j2.status_code == 201
        job2_id = j2.json()["job_id"]
        task3 = _ready(ws, worker_id)["payload"]
        ws.send_json(probe.message(
            "task.result", **{k: task3[k] for k in probe.TASK_IDS},
            iterations=reference_monte_carlo_tile(task3["input"]), compute_ms=1.0, backend="cpu",
        ))
        ack3 = ws.receive_json()
        assert ack3["payload"]["status"] == "committed"
        s2 = host.get(f"/api/v1/jobs/{job2_id}").json()
        assert s2["job"]["status"] == "completed"
        assert s2["report"]["verification_status"] == "reference_matched"

