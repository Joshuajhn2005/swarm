import argparse
import hashlib
import json
import statistics
import struct
import subprocess
import time

from pathlib import Path
from concurrent.futures import (
    ThreadPoolExecutor,
    wait,
    FIRST_COMPLETED
)

from apps.coordinator.engine.service import EngineService, KERNEL


WORKER = Path(__file__).with_name("local_worker.mjs").resolve()


# Send a computational task to a Node.js worker.
def compute(process, geometry):

    process.stdin.write(json.dumps(geometry) + "\n")
    process.stdin.flush()

    line = process.stdout.readline()

    if not line:
        raise RuntimeError("Worker exited unexpectedly")

    result = json.loads(line)

    if "error" in result:
        raise RuntimeError(result["error"])

    return result


# Execute one complete benchmark.
def run(count, size, iterations):

    engine = EngineService(lease_ms=120000)

    processes = {}
    pool = ThreadPoolExecutor(max_workers=count)
    pending = {}

    try:

        # Start independent computational workers.
        for index in range(count):

            wid = f"local-{index}"

            processes[wid] = subprocess.Popen(
                ["node", str(WORKER)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                bufsize=1
            )

            engine.on_worker_join(wid, [KERNEL], 1)

        # Warm up workers before measuring performance.
        warm = {
            "image_width": 64,
            "image_height": 64,
            "x": 0,
            "y": 0,
            "width": 64,
            "height": 64,
            "max_iterations": 512
        }

        warmups = [
            pool.submit(compute, process, warm)
            for process in processes.values()
        ]

        done, unfinished = wait(warmups, timeout=60)

        if unfinished:
            raise TimeoutError("Worker warmup timed out")

        for future in done:
            future.result()

        # Begin performance measurement.
        start = time.monotonic()

        job = engine.create_job({
            "kernel": KERNEL,
            "image_width": size,
            "image_height": size,
            "max_iterations": iterations
        })

        jid = job["job_id"]

        # Assign available work to a worker.
        def claim(wid):

            msg = engine.on_worker_ready(
                wid, 1, time.monotonic()
            )

            if msg["type"] == "task.assign":

                assignment = msg["payload"]

                future = pool.submit(
                    compute,
                    processes[wid],
                    assignment["input"]
                )

                pending[future] = (wid, assignment)

        # Give every worker its first task.
        for wid in processes:
            claim(wid)

        # Collect results and assign more work.
        while pending:

            done, _ = wait(
                pending,
                timeout=60,
                return_when=FIRST_COMPLETED
            )

            if not done:
                raise TimeoutError("Worker result timed out")

            for future in done:

                wid, assignment = pending.pop(future)

                payload = {
                    key: assignment[key]
                    for key in (
                        "job_id",
                        "task_id",
                        "attempt_id"
                    )
                }

                payload.update(future.result())

                ack = engine.on_worker_result(
                    wid,
                    payload,
                    time.monotonic()
                )

                if ack["payload"]["status"] != "committed":
                    raise RuntimeError(
                        f"Unexpected acknowledgement: {ack}"
                    )

                claim(wid)

        elapsed = time.monotonic() - start

        job = engine.get_job(jid)

        if job["status"] != "completed":
            raise RuntimeError(f"Job incomplete: {job}")

        pixels = engine.get_image(jid)

        # Verify that every benchmark produces
        # the same computational result.
        digest = hashlib.sha256(
            struct.pack(f"<{len(pixels)}H", *pixels)
        ).hexdigest()

        counts = {
            worker["worker_id"]: worker["completed_tasks"]
            for worker in engine.list_workers()
        }

        return elapsed, digest, counts

    finally:

        # Release computational resources.
        for process in processes.values():
            if process.poll() is None:
                process.terminate()

        pool.shutdown(wait=True, cancel_futures=True)

        for process in processes.values():

            try:
                process.wait(timeout=5)

            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

            process.stdin.close()
            process.stdout.close()


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--workers", nargs="+", type=int, default=[1, 2, 4]
    )

    parser.add_argument("--size", type=int, default=512)
    parser.add_argument("--iterations", type=int, default=1024)
    parser.add_argument("--repeat", type=int, default=3)

    args = parser.parse_args()

    if (
        1 not in args.workers
        or len(set(args.workers)) != len(args.workers)
        or any(not 1 <= n <= 8 for n in args.workers)
        or not 64 <= args.size <= 1024
        or not 1 <= args.iterations <= 4096
        or not 1 <= args.repeat <= 10
    ):
        parser.error("Invalid benchmark configuration")

    samples = {n: [] for n in args.workers}
    reference = None

    print("SWARM - LOCAL CPU BENCHMARK")

    for repeat in range(args.repeat):

        order = (
            args.workers
            if repeat % 2 == 0
            else list(reversed(args.workers))
        )

        for count in order:

            elapsed, digest, counts = run(
                count,
                args.size,
                args.iterations
            )

            if reference is None:
                reference = digest

            elif digest != reference:
                raise RuntimeError("Output checksum mismatch")

            samples[count].append(elapsed)

            print(
                f"Run {repeat + 1} | "
                f"{count} workers | "
                f"{elapsed:.3f}s | "
                f"Tiles: {counts}"
            )

    baseline = statistics.median(samples[1])

    print("\nWorkers | Median Time | Speedup")

    for count in args.workers:

        median = statistics.median(samples[count])

        print(
            f"{count:7} | "
            f"{median:.3f}s | "
            f"{baseline / median:.2f}x"
        )

    print(f"\nIdentical output SHA-256: {reference}")
    print("Local CPU processes only. Not a network or GPU benchmark.")


if __name__ == "__main__":
    main()
