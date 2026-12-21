"""Runnable LAN pilot developer workflow using the installed SWARM Python SDK.

Demonstrates:
1. Discovering available resources and supported kernels with a scoped API token.
2. Submitting one or more Monte Carlo reference jobs (no automatic submit retries).
3. Streaming progress over Server-Sent Events (SSE) until completion.
4. Downloading the binary output and verifying its SHA-256 against the known reference.
5. Optionally verifying queued-job cancellation and historical result lookup after a newer job completes.

Usage:
    set SWARM_TOKEN=<scoped-token>
    python examples/lan_pilot_workflow.py --origin http://127.0.0.1:8001 --size 256 --jobs 2
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError

from swarm import SwarmClient

# Independent reference digests for monte-carlo.v1 (matches coordinator verification table).
MONTE_CARLO_REFERENCES: dict[tuple[int, int], str] = {
    (64, 64): "25e54141dc89906c82c1c004b8bbebd31029836104410001b657d6f284be809b",
    (256, 1024): "536bab12c9aea79a8f1b16f920027235b065a81e77d7638f9f7a5338c072b058",
    (512, 1024): "c709e64588e997b10d0c96e35e2fb33c03c505f9b74e80051bb70e7ad48ab9cf",
    (1024, 4096): "efa9e74876b026dfe5a5268217f19925e3b592e55f73426394c94173f87f15d0",
}

DEFAULT_ITERATIONS = {64: 64, 256: 1024, 512: 1024, 1024: 4096}


def describe_http_error(exc: HTTPError) -> str:
    hints = {
        401: "Invalid, expired, or revoked token. Issue a fresh token with POST /api/v1/tokens.",
        403: "Token lacks required scope (needs resources:read, jobs:write, jobs:read) or access denied.",
        409: "No compatible worker connected for this kernel/backend (or job result unavailable).",
        429: "Rate limit or queue depth limit reached. Honor Retry-After before retrying.",
    }
    hint = hints.get(exc.code, "Check coordinator logs and request parameters.")
    return f"HTTP {exc.code}: {exc.reason} ({hint})"


def submit_no_retry(client: SwarmClient, **kwargs):
    """Submit exactly once; never auto-retry non-idempotent POST /api/v1/jobs."""
    try:
        return client.submit("monte-carlo.v1", **kwargs)
    except (TimeoutError, ConnectionError, OSError) as exc:
        print(
            "SUBMIT UNCERTAIN (no automatic retry performed because POST /api/v1/jobs "
            "is not idempotent).\n"
            f"Error: {type(exc).__name__}: {exc}\n"
            "Recovery: list recent jobs with `swarm jobs --limit 10` (or client.jobs()) "
            "before resubmitting so you do not enqueue duplicate work.",
            file=sys.stderr,
        )
        raise


def stream_progress(client: SwarmClient, job_id: str, label: str) -> dict:
    last_key = None
    for event in client.events(job_id):
        job = event.get("job") if isinstance(event.get("job"), dict) else {}
        status = event.get("status") or job.get("status")
        progress = event.get("progress") if isinstance(event.get("progress"), dict) else {}
        done = event.get("completed_tiles", progress.get("completed_tiles"))
        total = event.get("total_tiles", progress.get("total_tiles"))
        key = (status, done, total)
        if key != last_key:
            last_key = key
            if done is not None and total is not None:
                print(f"  [{label}] status={status} tiles={done}/{total}", flush=True)
            else:
                print(f"  [{label}] status={status}", flush=True)
        if status in {"completed", "failed", "cancelled"}:
            break
    # Always fetch the authoritative status snapshot (including report & workers)
    return client.status(job_id)


def run_verified_job(
    client: SwarmClient,
    *,
    label: str,
    size: int,
    iterations: int,
    backend: str,
    priority: int,
    verify: str,
    output_path: Path | None = None,
) -> dict:
    job = submit_no_retry(
        client,
        size=size,
        iterations=iterations,
        backend=backend,
        priority=priority,
        verify=verify,
    )
    print(f"[{label}] submitted job_id={job.job_id} status={job.get('status')}", flush=True)

    snap = stream_progress(client, job.job_id, label)
    final_status = snap["job"]["status"]
    if final_status != "completed":
        raise RuntimeError(f"[{label}] job {job.job_id} ended with status={final_status}: {snap['job'].get('error')}")

    raw = client.result(job.job_id)
    digest = hashlib.sha256(raw).hexdigest()
    expected = MONTE_CARLO_REFERENCES.get((size, iterations))
    if expected is not None and digest != expected:
        raise RuntimeError(f"[{label}] SHA-256 mismatch: got {digest}, expected {expected}")

    if output_path is not None:
        output_path.write_bytes(raw)

    report = snap.get("report") or {}
    contributors = [
        {
            "worker_id": w["worker_id"],
            "peer": w.get("peer"),
            "completed_tasks": w["completed_tasks"],
            "tiles_by_backend": w.get("tiles_by_backend", {}),
        }
        for w in snap.get("workers", [])
        if w.get("completed_tasks", 0) > 0
    ]
    summary = {
        "label": label,
        "job_id": job.job_id,
        "status": final_status,
        "elapsed_seconds": snap.get("elapsed_seconds"),
        "bytes": len(raw),
        "sha256": digest,
        "reference_matched": expected == digest if expected is not None else None,
        "verification_status": report.get("verification_status"),
        "contributors": contributors,
    }
    print(
        f"[{label}] verified job_id={job.job_id} bytes={len(raw)} "
        f"sha256={digest[:12]}... match={summary['reference_matched']} "
        f"ver={summary['verification_status']} elapsed={summary['elapsed_seconds']}s",
        flush=True,
    )
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="SWARM LAN pilot developer workflow example")
    parser.add_argument("--origin", default=None, help="Coordinator origin (default SWARM_ORIGIN or http://127.0.0.1:8001)")
    parser.add_argument("--token-env", default="SWARM_TOKEN", help="Environment variable holding the scoped API token")
    parser.add_argument("--size", type=int, default=256, choices=sorted(DEFAULT_ITERATIONS))
    parser.add_argument("--iterations", type=int, default=None)
    parser.add_argument("--backend", default="auto", choices=("auto", "cpu", "webgpu"))
    parser.add_argument("--verify", default="spot_check", choices=("none", "spot_check"))
    parser.add_argument("--jobs", type=int, default=2, help="Consecutive jobs to run on the same worker session")
    parser.add_argument("--demo-queue-cancel", action="store_true", help="Also verify queued-job cancellation and older-result lookup")
    parser.add_argument("--output", type=Path, default=None, help="Optional path to save the last verified result bytes")
    parser.add_argument("--report", type=Path, default=None, help="Optional path to save sanitized JSON workflow evidence")
    args = parser.parse_args(argv)

    token = os.environ.get(args.token_env, "")
    if not token:
        print(f"ERROR: Set {args.token_env} to a scoped API token (resources:read, jobs:write, jobs:read).", file=sys.stderr)
        return 2

    iterations = args.iterations if args.iterations is not None else DEFAULT_ITERATIONS[args.size]
    client = SwarmClient(token, args.origin)

    try:
        # 1. Discover resources and supported kernels
        resources = client.resources()
        kernels = client.kernels()
        supported = [k["id"] for k in kernels.get("kernels", [])]
        print(
            f"Discovered: connected_workers={resources['connected_workers']} "
            f"healthy_workers={resources['healthy_workers']} "
            f"backends={resources['declared_backends']} "
            f"kernels={supported}",
            flush=True,
        )
        if resources["healthy_workers"] < 1 or "monte-carlo.v1" not in resources.get("supported_kernels", []):
            print("ERROR: No healthy monte-carlo.v1 worker is connected. Pair a contributor and retry.", file=sys.stderr)
            return 2

        initial_worker_ids = sorted(w["worker_id"] for w in resources.get("workers", []))

        # 2. Submit consecutive jobs reusing the same contributor session
        job_summaries = []
        for idx in range(1, args.jobs + 1):
            out_path = args.output if idx == args.jobs else None
            job_summaries.append(
                run_verified_job(
                    client,
                    label=f"job-{idx}",
                    size=args.size,
                    iterations=iterations,
                    backend=args.backend,
                    priority=50,
                    verify=args.verify,
                    output_path=out_path,
                )
            )

        after_resources = client.resources()
        final_worker_ids = sorted(w["worker_id"] for w in after_resources.get("workers", []))
        same_session = initial_worker_ids == final_worker_ids

        # 3. Optional queued-job cancellation + older result lookup after newer job completes
        queue_cancel_evidence = None
        if args.demo_queue_cancel:
            active_job = submit_no_retry(
                client, size=256, iterations=1024, backend=args.backend, priority=50, verify="none"
            )
            queued_job = submit_no_retry(
                client, size=64, iterations=64, backend=args.backend, priority=20, verify="none"
            )
            print(
                f"[queue-demo] active={active_job.job_id} ({active_job.get('status')}) "
                f"queued={queued_job.job_id} ({queued_job.get('status')})",
                flush=True,
            )
            cancel_resp = client.cancel(queued_job.job_id)
            queued_after = client.status(queued_job.job_id)
            active_done = stream_progress(client, active_job.job_id, "queue-active")
            active_bytes = client.result(active_job.job_id)
            active_sha = hashlib.sha256(active_bytes).hexdigest()
            assert active_sha == MONTE_CARLO_REFERENCES[(256, 1024)]

            # Verify older job-1 result is still retrievable after newer jobs completed
            first_job = job_summaries[0]
            refetched_sha = hashlib.sha256(client.result(first_job["job_id"])).hexdigest()
            assert refetched_sha == first_job["sha256"]

            queue_cancel_evidence = {
                "active_job_id": active_job.job_id,
                "active_status": active_done["job"]["status"],
                "active_sha256": active_sha,
                "queued_job_id": queued_job.job_id,
                "cancel_response": cancel_resp,
                "queued_final_status": queued_after["job"]["status"],
                "first_job_refetched_sha256": refetched_sha,
                "first_job_still_matches": refetched_sha == first_job["sha256"],
            }
            print(
                f"[queue-demo] cancelled queued={queued_job.job_id} -> {queued_after['job']['status']}; "
                f"active={active_job.job_id} -> {active_done['job']['status']}; "
                f"older result {first_job['job_id']} still matched={queue_cancel_evidence['first_job_still_matches']}",
                flush=True,
            )

        evidence = {
            "origin": args.origin or os.environ.get("SWARM_ORIGIN") or "http://127.0.0.1:8001",
            "initial_worker_ids": initial_worker_ids,
            "final_worker_ids": final_worker_ids,
            "same_contributor_session": same_session,
            "jobs": job_summaries,
            "queue_cancel_and_history": queue_cancel_evidence,
        }
        if args.report is not None:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(evidence, indent=2), encoding="utf-8")

        print(json.dumps({"same_contributor_session": same_session, "jobs_completed": len(job_summaries)}))
        return 0
    except HTTPError as exc:
        print(describe_http_error(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
