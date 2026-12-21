"""Bounded simulated-worker scaling benchmark (NOT physical multi-device evidence)."""

import json
from pathlib import Path
import tempfile
import time

from apps.coordinator.engine.job_store import JobStore
from apps.coordinator.engine.scheduler import HeterogeneousScheduler
from apps.coordinator.engine.service import EngineService, KERNEL


def run_simulated_scale(worker_count: int, *, size: int = 256, with_sqlite: bool = False) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        store = JobStore(Path(tmp) / "scale.sqlite3") if with_sqlite else None
        engine = EngineService(lease_ms=30000, store=store)
        scheduler = HeterogeneousScheduler("adaptive")

        workers = []
        for idx in range(worker_count):
            wid = f"sim-{idx}"
            engine.on_worker_join(wid, [KERNEL], 1)
            workers.append(wid)

        t_start = time.perf_counter()
        job = engine.create_job(
            {"kernel": KERNEL, "image_width": size, "image_height": size, "max_iterations": 64},
            scheduling="adaptive",
        )
        jid = job["job_id"]
        total_tiles = job["total_tasks"]
        dispatches = 0
        payload_stub = [1] * 4096

        while engine.get_job(jid)["status"] != "completed":
            for wid in workers:
                pending = engine.pending_tiles(jid)
                if pending == 0:
                    break
                compat = {w: (f"p-{w}", "cpu") for w in workers}
                eligible = scheduler.eligible(compat, pending)
                if wid not in eligible:
                    continue
                limit = scheduler.limit(wid, pending, len(eligible))
                batch = engine.claim_batch(wid, limit, time.monotonic())
                if not batch:
                    continue
                dispatches += 1
                for item in batch:
                    task = item["payload"]
                    vals = payload_stub if (task["input"]["width"] * task["input"]["height"] == 4096) else [1] * (task["input"]["width"] * task["input"]["height"])
                    ack = engine.on_worker_result(
                        wid,
                        {
                            "job_id": task["job_id"],
                            "task_id": task["task_id"],
                            "attempt_id": task["attempt_id"],
                            "iterations": vals,
                            "compute_ms": 1.0,
                        },
                        time.monotonic(),
                    )
                    assert ack["payload"]["status"] == "committed"
                scheduler.observe(wid, len(batch), 0.004 * len(batch), sampled_at=time.monotonic())

        elapsed_s = time.perf_counter() - t_start
        return {
            "simulated": True,
            "workers": worker_count,
            "sqlite": with_sqlite,
            "grid": f"{size}x{size}",
            "tiles": total_tiles,
            "dispatches": dispatches,
            "coordinator_overhead_ms": round(elapsed_s * 1000.0, 2),
            "tiles_per_sec": round(total_tiles / max(elapsed_s, 1e-6), 1),
        }


def main():
    results = []
    for n in (1, 4, 8, 16, 32):
        results.append(run_simulated_scale(n, size=256, with_sqlite=False))
    for n in (1, 4, 16):
        results.append(run_simulated_scale(n, size=256, with_sqlite=True))
    print(json.dumps({"note": "Simulated worker coordinator throughput; not physical hardware benchmarks", "runs": results}, indent=2))


if __name__ == "__main__":
    main()
