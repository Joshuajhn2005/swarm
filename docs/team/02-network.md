# Member 2 — Networking, QR pairing and persistence

Your mission: make two real devices communicate over a trusted local network. You own the communication infrastructure, not the task allocation algorithm. SWARM is Shared Workload Acceleration through Resource Mobilization. A contributor scans a QR, taps Join once, and the browser handles everything else. No accounts, install, manual benchmark, manual task request or accessibility permissions for contributors. Do not claim GPU transfer.

## 0. Before writing code (Windows 10/11)

1. Accept the invitation to the private GitHub repository `Joshuajhn2005/swarm` using your own GitHub account. Never use the lead's login or token. Confirm you can open the Code tab. If invitation is pending, stop at tool installation.
2. Install Git for Windows from https://git-scm.com/download/win (default options; Git Credential Manager enabled). Install Visual Studio Code from https://code.visualstudio.com/ (optionally add to PATH). Install Python 3.12 from https://www.python.org/downloads/ (select Add Python to PATH and install launcher). Install Node.js 22 LTS from https://nodejs.org/ (npm comes with Node). Existing Node 24 is OK; CI uses Node 22. No paid tools, Docker, database server or GPU required. Restart PowerShell after installations. Install VS Code Python or ESLint extensions only if needed. Use PowerShell, not the browser developer console.
3. Check tools:

```powershell
git --version
py -3.12 --version
node --version
npm --version
code --version
```

If `py` is missing, check `python --version`; only use `python` if it reports 3.12. If npm is blocked by PowerShell execution policy, use `npm.cmd` rather than changing machine security settings. If `code` is missing, open VS Code manually with File > Open Folder.
4. Configure Git identity with YOUR details (replace placeholders, do not copy lead's email):

```powershell
git config --global user.name "Your Name"
git config --global user.email "YOUR_GITHUB_EMAIL_OR_NOREPLY"
```

5. Clone once in a personal folder (do not clone into a populated directory):

```powershell
cd $HOME
git clone https://github.com/Joshuajhn2005/swarm.git
cd swarm
git switch main
git pull --ff-only origin main
git status
code .
```

Complete Git Credential Manager's browser sign-in when requested. A 404 for the private repo often means invitation not accepted or wrong account; do not put tokens in clone URLs. Ask the lead if access fails. Keep the entire repo available so shared contracts/tests work; edit only your assigned paths.
6. Create isolated Python environment and run baseline tests from the repository root:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
npm.cmd test
```

No venv activation is required. Do not commit `.venv`, `node_modules`, generated files, credentials or personal data. If tests fail, send the exact command and error to the lead; do not change shared files to hide failures. The original M0 baseline had 3 Python and 2 JS tests; onboarding adds scope-policy tests, so counts will increase.
7. Verify the original prototype and worker sandbox:

```powershell
.\.venv\Scripts\python.exe -m uvicorn apps.coordinator.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000/health, http://127.0.0.1:8000/reference/ and http://127.0.0.1:8000/runtime/playground.html. Click Compute tile. Reference UI is simulated; sandbox is real local CPU work. Press Ctrl+C to stop server. If port occupied, use 8001 and change URLs.
8. Read `docs/architecture.md`, `docs/protocol.md`, `docs/team/integration-contract-v1.md`, and your own guide. The new integration contract is the implementation baseline for M1; worker wire schema remains the source of truth. Report a conflict, do not independently change the protocol.

## 1. Work on your own branch

```powershell
git switch main
git pull --ff-only origin main
git switch -c feat/network-worker-handshake
git status
```

If continuing an existing branch, use `git switch feat/network-worker-handshake` instead of `-c`. Never reset, force push, directly push main, or merge your own PR. Use new small feature branches for subsequent milestones. One owner per issue. Before each work session, `git fetch origin`; integrate main by `git merge origin/main` on your feature branch only. Resolve conflicts in owned files; ask lead for shared files.

## 2. Daily delivery routine

After implementing and testing a small coherent change:

```powershell
git status --short
git diff
.\.venv\Scripts\python.exe scripts/check_scope.py --lane network
git add <YOUR_EXPLICIT_CHANGED_PATHS>
git diff --cached --stat
git commit -m "feat(network): describe actual change"
git push -u origin feat/network-worker-handshake
```

Replace `<YOUR_EXPLICIT_CHANGED_PATHS>` with real relative paths; do not paste it literally. Push frequently, preferably each working day. Create a draft pull request from your feature branch to `main`, mention the issue, and update it with tests, screenshots/logs, known problems, run commands and next step. The lead reviews and merges only after CI and scope checks pass. If outside-scope files appear, stop; preserve your work and ask lead to move shared changes into a separate lead-owned PR. Don't circumvent the check. If you need help, include exact error output, branch, commit and what you tried. Do not report simulated benchmark values as measurements.

## 3. Your assigned files and first issue

Allowed paths: `apps/coordinator/api/`, `apps/coordinator/networking/`, `apps/coordinator/persistence/`, `apps/coordinator/main.py`, `packages/worker-client/`, `tests/network/`, `docs/modules/network/`. Everything else is read-only by team agreement. In particular do not edit engine, approved HTML, kernels, UI, schema, root dependency files, CI or CODEOWNERS. Ask lead for shared changes. First issue: M1-NET — Trusted LAN worker handshake with fake engine.

## 4. Implement in this exact order

- N1: Inspect `apps/coordinator/main.py` (current health and static mounts only), `docs/team/integration-contract-v1.md`, schema and fixtures. Preserve `/health`, `/reference/`, `/runtime`, `/kernels`. Create `networking/session.py`, `networking/worker_socket.py`, `api/sessions.py` and tests. First define session store, random expiring tokens using Python `secrets`, host-controlled session revoke, bounded device count; injectable clock for tests. Store token hashes where practical; never print tokens. Keep host credentials independent of worker credentials. Use `join_url` with fragment token where possible; client reads fragment, sends `worker.hello`, removes fragment from display/history; do not use tokens in query logs. Generate actual QR from URL with an approved dependency, not a decorative image. Request lead approval before adding dependencies.
- N2: Write a fake engine implementing the engine port documented in the integration contract. It returns one deterministic fixture `task.assign`, then idle; validates fixture result; does NOT pretend to be production engine. Add a FastAPI WebSocket route `/ws/worker` with schema validation, connection-bound worker identity, one slot, initial hello timeout, heartbeat deadline, max frame size, rate limits and explicit disconnect cleanup. Wrong type/order/worker/token must not allocate work. Server uses monotonic time for leases. Keep heartbeat independent of computation. Do not schedule from the networking layer; forward ready/result/failed/leave to engine port. Never trust client claimed throughput, timestamps or identity.
- N3: Implement worker-client adapter in `packages/worker-client/` using browser WebSocket, versioned message envelopes and fake runtime injection. On consent connect, send hello, accepted, automatic heartbeat/ready; on assign call runtime.run; send result/failed and await ack; idle wait; stop runtime, timers and socket on leave/error. Do not start computation on QR page load. No UI design work here; create a plain transport harness for testing if needed. The UI member consumes the adapter later.
- N4: Add host REST routes per approved contract, protected from worker access. Use fake engine for create/list/cancel/get, mock results clearly labelled. For M1, keep host routes localhost-only with explicit authentication design, serve worker route over private LAN only after host checks. Validate Origin (including actual configured origins) and reject unexpected origins. Do not use wildcard CORS with credentials. Ensure server exceptions return safe error messages. Before LAN test check Uvicorn WebSocket support: `python -m pip show websockets wsproto` may show missing packages because current M0 installs bare uvicorn. Ask lead to update shared requirements to a tested WebSocket-enabled version, e.g. `uvicorn[standard]==0.48.0`, and rerun CI; do not silently diverge dependencies. QR library also needs lead-approved pin. In unit tests use FastAPI TestClient WebSocket (no live server needed).
- N5: After fake handshake works, integrate lead's engine via agreed port; test with real browser runtime on laptop and phone. Bind `0.0.0.0` ONLY for intentional LAN testing with approved local addresses, never public Internet. In PowerShell `ipconfig` find IPv4 of Wi-Fi/hotspot; use that IP in worker join URL, not localhost. Both devices on same network. Windows Firewall: allow Python only on private networks if prompted; do not disable firewall. If AP client isolation prevents access, use authorized hotspot. Keep mobile tab foreground. Capture actual accepted/ready/assign/result/ack logs without tokens. No hardware sharing occurs in fake harness.
- N6 (after first integration): SQLite persistence adapter, transactions for completed result commits, idempotency, session/task recovery after restart, schema migrations; never store raw monotonic deadlines across restarts. Coordinate storage boundary with lead. Do not build separate scheduler. Test restart and stale attempts before merging. This is a separate issue/branch.

## 5. Run and test your module

From root, with fake-engine implementation added:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/network -q
.\.venv\Scripts\python.exe -m pytest -q
npm.cmd test
```

For actual LAN demo only after lead approves authentication and transport:

```powershell
.\.venv\Scripts\python.exe -m uvicorn apps.coordinator.main:app --host 0.0.0.0 --port 8000
```

Expected evidence: tests for valid and expired/revoked tokens, wrong origin, malformed/oversized messages, wrong worker ID, duplicate ready, premature result, heartbeat expiry, disconnect, scoped host API rejection, valid fixture exchange. Use injectable clocks instead of long sleeps. Integration report: actual QR link opens phone worker page, join consent occurs, real worker message exchange, logs sanitized, stop control works. Until real runtime connected, label results fake. Record exact setup and test commands in `docs/modules/network/README.md`.

## 6. Copy this prompt to your coding AI

You are implementing only the Networking/QR/Transport/Persistence lane of SWARM in the cloned private repo. Read README, docs/architecture.md, docs/protocol.md, docs/team/integration-contract-v1.md, docs/team/02-network.md and the existing worker JSON Schema/fixtures first. Inspect current git branch and baseline tests. Do not edit any path outside my assigned scope; request lead review for shared requirements, protocol or CI changes. Work on feat/network-worker-handshake. Build a testable fake engine port and real session/worker WebSocket handshake with strict validation and one automatic slot, token expiry/revocation, separate host auth, origin validation, heartbeat and safe cleanup. Implement browser worker-client adapter with injected fake runtime; no real scheduler logic or UI. Preserve M0 routes and kernel. Implement in small steps, explain every PowerShell command, test after each step, never push main, never disable firewall, never expose public server or log tokens. If dependency unavailable, ask lead to approve exact pin. Give me a list of files changed, reproducible tests, known blockers and next step; do not claim untested device networking works. Stop after N1-N3 for lead review before integrating real engine, then follow later milestones. Do not change the approved UI or expand scope to WebGPU/video. Keep all work recoverable in remote feature branches and draft PRs.
