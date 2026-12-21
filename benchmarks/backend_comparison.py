"""Run one controlled Monte Carlo series against a paired SWARM coordinator."""

import argparse
from collections import Counter
from getpass import getpass
import hashlib
import json
from pathlib import Path
from statistics import median

from benchmarks.lan_report import MONTE_CARLO_REFERENCES
from packages.swarm_client import SwarmClient


SETUPS = {
    "cpu": "cpu",
    "gpu": "webgpu",
}


def validate(snapshot, mode, workers, size):
    tiles = (size // 64) ** 2
    reference = MONTE_CARLO_REFERENCES[size, 1024]
    rows = snapshot["workers"]
    initial = set(snapshot["report"]["initial_workers"])
    if len(rows) != len(initial) or any(w["status"] == "disconnected" for w in rows):
        raise ValueError("Worker membership changed during the run")
    if {row["worker_id"] for row in rows} != initial or (workers is not None and workers != initial):
        raise ValueError("Worker membership changed between runs")
    profile = [(row["peer"], row["tiles_by_backend"]) for row in rows]
    if mode in SETUPS and profile != [("host", {SETUPS[mode]: tiles})]:
        raise ValueError(f"Expected only the laptop {mode.upper()} worker, with all {tiles} tiles committed")
    if mode == "mixed":
        routes = Counter()
        for peer, counts in profile:
            for backend, count in counts.items():
                routes[("lan" if peer.startswith("remote-") else peer, backend)] += count
        if (len(rows) != 3 or set(routes) != {("host", "cpu"), ("host", "webgpu"), ("lan", "cpu")}
                or sum(routes.values()) != tiles):
            raise ValueError("Mixed run requires committed work from laptop CPU, laptop WebGPU and LAN CPU")
    report = snapshot["report"]
    elapsed = snapshot["elapsed_seconds"]
    if (snapshot["job"]["status"] != "completed" or report["sha256"] != reference
            or report["was_paused"] or snapshot["job"]["recovered"] or elapsed is None or elapsed <= 0):
        raise ValueError("Unverified checksum, timing, or job state")
    return initial


def timing_totals(snapshot):
    samples = [row["timing"] for row in snapshot["workers"] if "timing" in row]
    if samples:
        return {key: sum(sample[key] for sample in samples) for key in samples[0]}
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("cpu", "gpu", "mixed"))
    parser.add_argument("output", type=Path)
    parser.add_argument("--origin", default="http://127.0.0.1:8001")
    parser.add_argument("--size", type=int, choices=(256, 512), default=256)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new report path")
    client = SwarmClient(getpass("Host control token: "), args.origin)
    runs = []
    workers = None
    failure = None
    try:
        for index in range(6):
            backend_policy = {"cpu":"cpu", "gpu":"webgpu", "mixed":"auto"}[args.mode]
            job = client.submit("monte-carlo.v1", size=args.size, iterations=1024,
                                scheduling="single", backend_policy=backend_policy)
            snapshot = client.wait(job["job_id"])
            record = dict(warmup=index == 0, snapshot=snapshot)
            runs.append(record)
            if snapshot["job"]["status"] != "completed":
                raise ValueError("Monte Carlo job did not complete")
            record["download_sha256"] = hashlib.sha256(client.result(job["job_id"])).hexdigest()
            if record["download_sha256"] != MONTE_CARLO_REFERENCES[args.size, 1024]:
                raise ValueError("Downloaded grid did not match the reference")
            workers = validate(snapshot, args.mode, workers, args.size)
            record["worker_timing_totals"] = timing_totals(snapshot)
            print(f"Run {index + 1}: {snapshot['elapsed_seconds']:.3f}s", flush=True)
    except (OSError, ValueError) as error:
        failure = str(error)
    durations = [run["snapshot"]["elapsed_seconds"] for run in runs[1:]] if failure is None else []
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(dict(mode=args.mode, size=args.size, failure=failure, runs=runs,
                       median_seconds=median(durations) if durations else None,
                       range_seconds=[min(durations), max(durations)] if durations else None),
                  output, indent=2)
    if failure:
        raise SystemExit(failure)


if __name__ == "__main__":
    main()
