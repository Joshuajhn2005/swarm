"""Developer and automation CLI for SWARM."""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sys
from urllib.error import HTTPError

from packages.frame_filter import filter_frame
from packages.swarm_client import SwarmClient, SwarmError


def reference_digest(value: str) -> str:
    if re.fullmatch(r"[0-9a-fA-F]{64}", value) is None:
        raise argparse.ArgumentTypeError("expected a 64-character hexadecimal SHA-256 digest")
    return value.lower()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="swarm", description="SWARM developer CLI")
    parser.add_argument("--origin", default=None, help="Coordinator origin (default SWARM_ORIGIN or http://127.0.0.1:8001)")
    parser.add_argument("--token", default=None, help="Host or scoped API token (default SWARM_TOKEN)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="Check coordinator health")
    sub.add_parser("resources", help="Inspect connected workers and participant resources")
    sub.add_parser("kernels", help="List supported computational kernels")
    sub.add_parser("diagnostics", help="Export privacy-preserving diagnostics")
    sub.add_parser("check", help="Check the prerequisites for a first LAN pilot job")

    jobs_p = sub.add_parser("jobs", help="List jobs")
    jobs_p.add_argument("--status", default=None)
    jobs_p.add_argument("--limit", type=int, default=50)

    submit_p = sub.add_parser("submit", help="Submit a computational job")
    submit_p.add_argument("kernel", choices=("mandelbrot.v1", "monte-carlo.v1", "convolution.v1"))
    submit_p.add_argument("--size", type=int, default=512)
    submit_p.add_argument("--iterations", type=int, default=1024)
    submit_p.add_argument("--scheduling", choices=("single", "fixed", "adaptive"), default="adaptive")
    submit_p.add_argument("--backend", choices=("auto", "cpu", "webgpu"), default="auto")
    submit_p.add_argument("--priority", type=int, default=50)
    submit_p.add_argument("--verify", choices=("none", "spot_check"), default="none")
    submit_p.add_argument("--input-json", type=Path, default=None)
    submit_p.add_argument("--idempotency-key", help="Saved key for retrying the same submission")
    submit_p.add_argument("--wait", action="store_true")
    submit_p.add_argument("--output", type=Path, default=None)

    frame_p = sub.add_parser("filter-frame", help="Filter a binary PGM or PPM frame on the SWARM pool")
    frame_p.add_argument("source", type=Path)
    frame_p.add_argument("output", type=Path)
    frame_p.add_argument("--preset", default="sharpen_3x3")
    frame_p.add_argument("--backend", choices=("auto", "cpu", "webgpu"), default="auto")
    frame_p.add_argument("--timeout", type=float, default=120.0)
    frame_p.add_argument("--idempotency-key", help="Saved key for retrying the same frame and settings")

    status_p = sub.add_parser("status", help="Inspect a job status")
    status_p.add_argument("job_id")

    wait_p = sub.add_parser("wait", help="Wait for a job to finish")
    wait_p.add_argument("job_id")
    wait_p.add_argument("--timeout", type=float, default=120.0)

    watch_p = sub.add_parser("watch", help="Stream live progress for an existing job")
    watch_p.add_argument("job_id")
    watch_p.add_argument("--reconnect-attempts", type=int, choices=range(11), default=3,
                         metavar="0-10", help="Maximum reconnect attempts (default: 3)")

    result_p = sub.add_parser("result", help="Download completed binary job output")
    result_p.add_argument("job_id")
    result_p.add_argument("--output", type=Path, required=True)
    result_p.add_argument("--expect-sha256", type=reference_digest,
                          help="Write the output only if its SHA-256 matches this reference")

    cancel_p = sub.add_parser("cancel", help="Cancel a queued or running job")
    cancel_p.add_argument("job_id")

    tok_p = sub.add_parser("tokens", help="Manage scoped API tokens")
    tok_sub = tok_p.add_subparsers(dest="tok_action", required=True)
    tok_create = tok_sub.add_parser("create")
    tok_create.add_argument("name")
    tok_create.add_argument("--scopes", nargs="+", default=["jobs:read", "jobs:write", "resources:read"])
    tok_create.add_argument("--rate-limit", type=int, default=120)
    tok_sub.add_parser("list")
    tok_revoke = tok_sub.add_parser("revoke")
    tok_revoke.add_argument("token_id")

    return parser


def watch_job(client: SwarmClient, job_id: str, reconnect_attempts: int) -> int:
    try:
        with closing(client.events(job_id, reconnect_attempts=reconnect_attempts)) as events:
            for snapshot in events:
                status = snapshot["status"]
                label = "paused" if status == "running" and snapshot.get("paused") else status
                parts = [label]
                total = snapshot.get("total_tasks")
                if total is not None and not snapshot.get("data_pruned"):
                    parts.append(f"{snapshot['committed_tasks']}/{total} tiles")
                if status == "queued" and snapshot.get("queue_position") is not None:
                    parts.append(f"queue position {snapshot['queue_position']}")
                if status == "completed" and snapshot.get("verification_status"):
                    parts.append(snapshot["verification_status"])
                if snapshot.get("error"):
                    parts.append(snapshot["error"])
                print(" | ".join(parts), flush=True)
                if status in {"completed", "cancelled", "failed"}:
                    return 0 if status == "completed" else 1
    except KeyboardInterrupt:
        print("Stopped watching.", file=sys.stderr)
        return 130
    except (SwarmError, OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 1


def check_pilot(client: SwarmClient) -> int:
    health = client.health()
    database = health["database"]
    resources = client.resources()
    workers = resources["workers"]
    compatible = sum(
        "monte-carlo.v1" in worker["kernels"] and not worker["quarantined"]
        for worker in workers
    )
    print(f"Coordinator: {health['status']}")
    print(f"Persistence: {database['status']}")
    print(f"Connected workers: {resources['connected_workers']} ({compatible} ready for Monte Carlo)")

    ready = True
    if health["status"] != "ok" or not database["ok"]:
        print("Check the coordinator log and SQLite path before submitting.", file=sys.stderr)
        ready = False
    elif not database["configured"]:
        print("Set SWARM_DB when starting the coordinator to enable keyed jobs.", file=sys.stderr)
        ready = False
    if not compatible:
        print("Open the host console and pair a contributor that supports Monte Carlo.", file=sys.stderr)
        ready = False
    return 0 if ready else 1


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "check":
        try:
            return check_pilot(SwarmClient(args.token, args.origin))
        except HTTPError as exc:
            if exc.code in {401, 403}:
                print("Use a valid host token or a scoped token with resources:read.", file=sys.stderr)
            else:
                print(f"Coordinator check returned HTTP {exc.code}.", file=sys.stderr)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
        except OSError:
            print("Could not reach the coordinator. Start swarm-host and check SWARM_ORIGIN.", file=sys.stderr)
        return 1
    client = SwarmClient(args.token, args.origin)

    if args.command == "health":
        print(json.dumps(client.health(), indent=2))
    elif args.command == "resources":
        print(json.dumps(client.resources(), indent=2))
    elif args.command == "kernels":
        print(json.dumps(client.kernels(), indent=2))
    elif args.command == "diagnostics":
        print(json.dumps(client.diagnostics(), indent=2))
    elif args.command == "jobs":
        print(json.dumps(client.jobs(status=args.status, limit=args.limit), indent=2))
    elif args.command == "submit":
        input_data = json.loads(args.input_json.read_text(encoding="utf-8")) if args.input_json else None
        job = client.submit(
            args.kernel,
            input_data=input_data,
            size=args.size,
            iterations=args.iterations,
            scheduling=args.scheduling,
            backend=args.backend,
            priority=args.priority,
            verify=args.verify,
            idempotency_key=args.idempotency_key,
        )
        if not args.wait:
            print(json.dumps(dict(job), indent=2))
        else:
            snap = job.wait()
            print(json.dumps(snap, indent=2))
            if args.output and snap["job"]["status"] == "completed":
                args.output.write_bytes(job.result())
    elif args.command == "status":
        print(json.dumps(client.status(args.job_id), indent=2))
    elif args.command == "filter-frame":
        try:
            if args.timeout <= 0:
                raise ValueError("Timeout must be positive")
            result = filter_frame(
                client, args.source, args.output, preset=args.preset, backend=args.backend,
                timeout=args.timeout, idempotency_key=args.idempotency_key,
            )
        except (HTTPError, OSError, ValueError, RuntimeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(json.dumps(result, indent=2))
    elif args.command == "wait":
        print(json.dumps(client.wait(args.job_id, timeout=args.timeout), indent=2))
    elif args.command == "watch":
        return watch_job(client, args.job_id, args.reconnect_attempts)
    elif args.command == "result":
        try:
            result = client.result(args.job_id)
            if args.expect_sha256 is not None:
                actual = hashlib.sha256(result).hexdigest()
                if actual != args.expect_sha256:
                    print(f"SHA-256 verification failed (expected {args.expect_sha256}, got {actual}).", file=sys.stderr)
                    return 1
            args.output.write_bytes(result)
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(f"Wrote {args.output}" + (" (SHA-256 verified)" if args.expect_sha256 is not None else ""))
    elif args.command == "cancel":
        print(json.dumps(client.cancel(args.job_id), indent=2))
    elif args.command == "tokens":
        if args.tok_action == "create":
            print(json.dumps(client.create_token(args.name, scopes=args.scopes, rate_limit_per_min=args.rate_limit), indent=2))
        elif args.tok_action == "list":
            print(json.dumps(client.list_tokens(), indent=2))
        elif args.tok_action == "revoke":
            print(json.dumps(client.revoke_token(args.token_id), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
