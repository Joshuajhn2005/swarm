# SWARM — Engineering Foundation M0
Architecture V2.1. Four independent development lanes; one integration owner. Project name: SWARM.

## Run on Windows (PowerShell)
Requirements: Python 3.12+ and Node 22+; Git. Commands from this folder:
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
npm test
.\.venv\Scripts\python.exe -m uvicorn apps.coordinator.main:app --host 127.0.0.1 --port 8000
```
Open http://127.0.0.1:8000/reference/ for the approved **simulated** UI. Health: /health. Worker sandbox: /runtime/playground.html. The sandbox executes a real Mandelbrot tile using a dedicated Web Worker on the local device. It does NOT offload to other devices. Keep the server bound to localhost at M0. In another terminal, run `python -m benchmarks.scheduler_demo` with the venv interpreter, for a standalone lease demonstration. On Linux/macOS use `python3 -m venv .venv` and `.venv/bin/python`.

## Start here
- `docs/architecture.md`: boundaries and safe scope
- `docs/protocol.md` and `packages/protocol/worker-message.schema.json`: initial versioned worker messages
- `docs/team/`: detailed ownership and first issues
- `docs/continuity.md`: one-person fallback and handover rules
- `docs/github.md`: remote setup and review process
- `docs/acceptance.md`: milestones and evidence requirements

## What actually works at M0
Approved HTML reference, local FastAPI health/static service, deterministic sample compute kernel, Web Worker playground, isolated in-memory task lease skeleton, JSON Schema + fixtures, and local/CI unit tests. The coordinator, runtime and UI are NOT integrated. No live QR pairing, WebSocket execution, database, adaptive scheduling, actual distributed benchmarks or React conversion yet. No GPU transfer or speedup claim. The original HTML is a visual/interaction reference, not the application architecture.

Use feature branches off main; keep unfinished work in draft PRs. Do not commit keys, real user data, generated builds or virtual environments. All new code needs tests, docs and an integration owner. See `docs/github.md` before pushing.
