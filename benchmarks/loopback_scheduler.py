"""Compare the LAN probe modes over real loopback WebSockets with Node workers."""

import argparse
from collections import deque
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from http.client import HTTPConnection
import os
from pathlib import Path
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from threading import Event, Thread

from websockets.sync.client import connect

from benchmarks.local_cluster import WORKER, compute
from benchmarks.lan_report import MONTE_CARLO_REFERENCES, REFERENCES
from packages.swarm_client import SwarmClient

MODES = ("single", "fixed", "adaptive")


def request(port, path, token=None, method="GET"):
    headers = {"x-host-token": token} if token else {}
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, path, headers=headers)
        response = connection.getresponse()
        payload = json.load(response)
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}: {payload}")
        return payload
    finally:
        connection.close()


@contextmanager
def run_worker(port, token, kernel):
    with subprocess.Popen(
        ["node", str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        text=True, encoding="utf-8"
    ) as process:
        try:
            with connect(
                f"ws://127.0.0.1:{port}/ws/worker",
                origin=f"http://127.0.0.1:{port}", open_timeout=5, proxy=None,
            ) as ws:
                def receive():
                    return json.loads(ws.recv(timeout=30))

                def send(kind, **payload):
                    ws.send(json.dumps({"v": 1, "type": kind, "payload": payload}))

                send("worker.hello", join_token=token, slots=1, kernels=[kernel])
                worker_id = receive()["payload"]["worker_id"]
                warm = dict(image_width=64, image_height=64, x=0, y=0,
                            width=64, height=64, max_iterations=512, kernel=kernel)
                compute(process, warm)
                yield worker_id, ws, process, send, receive
        finally:
            process.terminate()


def work(port, token, ready, start, done, kernel="mandelbrot.v1"):
    with run_worker(port, token, kernel) as (wid, ws, process, send, receive):
        ready.set()
        if not start.wait(10):
            raise TimeoutError("Job did not start")
        while not done.is_set():
            send("worker.ready", worker_id=wid, free_slots=1)
            assignment = receive()
            batched = isinstance(assignment, list)
            if not batched and assignment["type"] == "worker.idle":
                done.wait(0.01)
                continue
            tasks = assignment if batched else [assignment]
            results = []
            for item in tasks:
                task = item["payload"]
                payload = compute(process, {**task["input"], "kernel": task["kernel"]})
                payload.update({key: task[key] for key in ("job_id", "task_id", "attempt_id")})
                results.append({"v": 1, "type": "task.result", "payload": payload})
            ws.send(json.dumps(results if batched else results[0]))
            acknowledgement = receive()
            acks = acknowledgement if batched else [acknowledgement]
            if len(acks) != len(tasks) or any(ack["payload"]["status"] != "committed" for ack in acks):
                raise RuntimeError("Coordinator failed to commit results")


def sample(port, mode, workers, kernel, size, iterations, *, database=None, verify_download=False):
    # Start a fresh coordinator in a subprocess and read its codes privately.
    env = dict(os.environ, SWARM_DB=str(database) if database is not None else "",
               SWARM_MAX_WORKERS=str(workers), SWARM_RELAY_KEY="", SWARM_RELAY_ORIGIN="")
    process = subprocess.Popen(
        [sys.executable, "-u", "-m", "uvicorn", "benchmarks.lan_probe:app",
         "--host", "127.0.0.1", "--port", str(port), "--no-proxy-headers",
         "--no-access-log", "--log-level", "error"],
        env=env, stdout=subprocess.PIPE, text=True, encoding="utf-8",
    )
    try:
        codes = {}
        for line in iter(process.stdout.readline, ""):
            label, _, value = line.strip().partition(": ")
            if label in {"Join code", "Host control token"}:
                codes[label] = value
            if len(codes) == 2:
                break
        if len(codes) != 2:
            raise RuntimeError("Benchmark coordinator did not provide startup codes")
        host_token = codes["Host control token"]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            # Drain progress output so it cannot block final commits.
            output = Thread(target=deque, args=(process.stdout, 0), daemon=True)
            output.start()
            deadline = time.monotonic() + 10
            while True:
                try:
                    request(port, "/benchmark/status", host_token)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
            start, done = Event(), Event()
            readiness = [Event() for _ in range(workers)]
            futures = [pool.submit(work, port, codes["Join code"], ready, start, done, kernel)
                       for ready in readiness]
            try:
                for ready, future in zip(readiness, futures):
                    if not ready.wait(10):
                        if future.done():
                            future.result()
                        raise TimeoutError("Worker did not connect")
                request(port, f"/benchmark/start?expected_workers={workers}&scheduling={mode}"
                              f"&kernel={kernel}&size={size}&iterations={iterations}",
                        host_token, method="POST")
                start.set()
                deadline = time.monotonic() + 40
                while time.monotonic() < deadline:
                    status = request(port, "/benchmark/status", host_token)
                    if status["job"]["status"] == "completed":
                        break
                    for future in futures:
                        if future.done():
                            future.result()
                    time.sleep(0.03)
                else:
                    raise TimeoutError("Job did not complete")
            finally:
                done.set()
                start.set()
            for future in futures:
                future.result()
        report = status["report"]
        references = REFERENCES if kernel == "mandelbrot.v1" else MONTE_CARLO_REFERENCES
        expected = references.get((size, iterations))
        if not report["sha256"] or (expected and report["sha256"] != expected):
            raise RuntimeError("Unexpected output checksum")
        if verify_download:
            client = SwarmClient(host_token, f"http://127.0.0.1:{port}")
            downloaded = hashlib.sha256(client.result(status["job"]["job_id"])).hexdigest()
            if downloaded != expected:
                raise RuntimeError("Downloaded output does not match the independent reference")
        return status
    finally:
        process.terminate()
        process.wait(timeout=10)
        if "output" in locals():
            output.join(timeout=5)
        process.stdout.close()


def compare_storage(port, scheduling, workers, kernel, size, iterations, repeat):
    """Compare fresh coordinators with identical settings and alternating run order."""
    configurations = ("memory", "sqlite")
    trials = []
    with TemporaryDirectory(prefix="swarm-storage-profile-") as directory:
        for round_index in range(repeat + 1):
            order = configurations if round_index % 2 == 0 else configurations[::-1]
            for storage in order:
                database = Path(directory) / f"round-{round_index}.sqlite3" if storage == "sqlite" else None
                status = sample(port, scheduling, workers, kernel, size, iterations,
                                database=database, verify_download=True)
                timings = [worker["timing"] for worker in status["workers"] if "timing" in worker]
                if not timings:
                    raise RuntimeError(f"No worker timing samples reported for {storage}")
                totals = {key: sum(row[key] for row in timings) for key in timings[0]}
                expected_writes = status["job"]["total_tasks"] if storage == "sqlite" else 0
                if totals["sqlite_tile_write_samples"] != expected_writes:
                    raise RuntimeError(f"Unexpected SQLite tile-write sample count for {storage}")
                wal = database.with_name(database.name + "-wal") if database is not None else None
                trial = {
                    "round": round_index, "storage": storage, "warmup": round_index == 0,
                    "elapsed_seconds": status["elapsed_seconds"], "sha256": status["report"]["sha256"],
                    "worker_timing_totals": totals, "database_bytes": database.stat().st_size if database else 0,
                    "wal_bytes": wal.stat().st_size if wal is not None and wal.exists() else 0,
                }
                trials.append(trial)
                label = "warm-up" if round_index == 0 else f"round {round_index}"
                print(f"{label:8} {storage:6} {trial['elapsed_seconds']:.3f} s", flush=True)
    summary = {}
    for storage in configurations:
        measured = [row for row in trials if row["storage"] == storage and not row["warmup"]]
        elapsed = [row["elapsed_seconds"] for row in measured]
        summary[storage] = {
            "elapsed_median_seconds": statistics.median(elapsed),
            "elapsed_range_seconds": [min(elapsed), max(elapsed)],
            "median_worker_timing_totals": {
                key: statistics.median(row["worker_timing_totals"][key] for row in measured)
                for key in measured[0]["worker_timing_totals"]
            },
        }
    return {"kernel": kernel, "size": size, "iterations": iterations, "scheduling": scheduling,
            "workers": workers, "trials": trials, "summary": summary}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8104)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--workers", type=int, choices=(1, 2, 3, 4), default=2)
    parser.add_argument("--kernel", choices=("mandelbrot.v1", "monte-carlo.v1"), default="mandelbrot.v1")
    parser.add_argument("--size", type=int, default=1024)
    parser.add_argument("--iterations", type=int, default=4096)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--compare-storage", action="store_true", help="Compare in-memory and disposable SQLite runs")
    parser.add_argument("--storage-scheduling", choices=MODES, default="adaptive",
                        help="Scheduler used for both arms of the storage comparison")
    options = parser.parse_args()
    if options.repeat < 1:
        parser.error("--repeat must be positive")
    if options.compare_storage:
        references = REFERENCES if options.kernel == "mandelbrot.v1" else MONTE_CARLO_REFERENCES
        if (options.size, options.iterations) not in references:
            parser.error("Storage comparison requires a workload with an independent reference digest")
        if options.output and options.output.exists():
            parser.error("Choose a new report path")
        report = compare_storage(options.port, options.storage_scheduling, options.workers,
                                 options.kernel, options.size, options.iterations, options.repeat)
        for storage, stats in report["summary"].items():
            lo, hi = stats["elapsed_range_seconds"]
            print(f"{storage:6} median {stats['elapsed_median_seconds']:.3f} s (range {lo:.3f} to {hi:.3f} s)")
        if options.output:
            with options.output.open("x", encoding="utf-8") as output:
                json.dump(report, output, indent=2)
        return
    samples = {mode: [] for mode in MODES}
    reference = None
    for run in range(options.repeat):
        order = MODES[run % len(MODES):] + MODES[:run % len(MODES)]
        for mode in order:
            status = sample(options.port, mode, options.workers, options.kernel,
                            options.size, options.iterations)
            digest = status["report"]["sha256"]
            reference = reference or digest
            if digest != reference:
                raise RuntimeError("Scheduling mode changed the output checksum")
            samples[mode].append(status)
            print(f"{run + 1} {mode:8} {status['elapsed_seconds']:.3f} s", flush=True)
    for mode, states in samples.items():
        seconds = [state["elapsed_seconds"] for state in states]
        print(f"{mode:8} median {statistics.median(seconds):.3f} s "
              f"(range {min(seconds):.3f} to {max(seconds):.3f} s)")
    if options.output:
        options.output.write_text(json.dumps(samples, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
