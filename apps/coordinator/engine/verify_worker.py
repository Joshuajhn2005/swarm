"""Persistent subprocess worker for GIL-free spot-check tile verification.

Reads one JSON request per line from stdin and writes one JSON response per line
to stdout so CPU-bound Python reference checks never hold the coordinator GIL
or stall the asyncio event loop.
"""

from __future__ import annotations

import json
import sys

from apps.coordinator.engine.verification import verify_tile


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            ok = verify_tile(req["kernel"], req["tile"], req["values"])
            resp = {"ok": bool(ok)}
        except Exception as exc:  # pragma: no cover - defensive boundary
            resp = {"ok": None, "error": str(exc)}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
