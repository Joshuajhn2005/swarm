# Member 1 — Lead: core computing engine, integration, continuity

You own the research contribution and the main repository. All teammates own separate lanes. You remain fallback owner for all code. No work is kept only on personal computers. Keep the approved SWARM-Final.html untouched. Mandatory CPU-first distributed computation; GPU/video later.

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
git switch -c feat/engine-job-lifecycle
git status
```

If continuing an existing branch, use `git switch feat/engine-job-lifecycle` instead of `-c`. Never reset, force push, directly push main, or merge your own PR. Use new small feature branches for subsequent milestones. One owner per issue. Before each work session, `git fetch origin`; integrate main by `git merge origin/main` on your feature branch only. Resolve conflicts in owned files; ask lead for shared files.

## 2. Daily delivery routine

After implementing and testing a small coherent change:

```powershell
git status --short
git diff
.\.venv\Scripts\python.exe scripts/check_scope.py --lane lead
git add <YOUR_EXPLICIT_CHANGED_PATHS>
git diff --cached --stat
git commit -m "feat(lead): describe actual change"
git push -u origin feat/engine-job-lifecycle
```

Replace `<YOUR_EXPLICIT_CHANGED_PATHS>` with real relative paths; do not paste it literally. Push frequently, preferably each working day. Create a draft pull request from your feature branch to `main`, mention the issue, and update it with tests, screenshots/logs, known problems, run commands and next step. The lead reviews and merges only after CI and scope checks pass. If outside-scope files appear, stop; preserve your work and ask lead to move shared changes into a separate lead-owned PR. Don't circumvent the check. If you need help, include exact error output, branch, commit and what you tried. Do not report simulated benchmark values as measurements.

## 3. Initial responsibility and setup

Existing repo `D:\SWARM\SWARM-Foundation` already initialized/pushed at d6cedac (per supplied terminal). Do NOT reclone or reinitialize if using it. In place of clone/setup above, verify `git status`, `git remote -v`, `git pull --ff-only origin main`. Existing .venv, Git, Node, pnpm, Python 3.12 and uv are ready. Keep your branch and worktree clean. Apply the onboarding patch on a separate chore branch before creating engine feature branch. Register teammates' GitHub handles in `.github/module-owners.json`; never guess usernames. Keep existing CODEOWNERS default lead, ruleset active and owner-only updates. No direct push to main; use own PR and admin bypass only when no reviewer, after checks pass. If teammates approve, ordinary peer review still useful. Lead bypass can skip all rules, so manually inspect checks and changed files every time.

## 4. Engine tasks in order

- E1: Inspect `engine/leases.py`, `benchmarks/scheduler_demo.py`, existing tests, kernel/schema/fixtures. Create `engine/service.py`, job model and deterministic tile generator; one job active at a time, explicit status transitions. M1 host dimensions 1..2048, clip <=64x64 tile edges, stable IDs, validate all fields. Use a single serialization boundary. Write `tests/engine/` tests. Existing LeaseQueue is isolated and in-memory; extend or wrap it rather than claim production functionality.
- E2: Implement contract engine port. Register worker capability, one slot, request task, assign unique attempt ID/lease, idle retry, validate result against bound worker/job/task/attempt and tile result length/range, commit once, ack stale/rejected. Validate geometry, reject duplicate ready/oversized input; don't mutate state on invalid message. On failure/disconnect requeue according to lease/retry policy. Cancel stops issuing work and prevents late result commits. Inject monotonic clock; no sockets in engine. Add deterministic tests for expired attempt, duplicate result, wrong worker, out of order, retry budget, cancellation, slow and fast worker. Aggregate image row-major with exact placement; compare to reference kernel fixture and host-only results.
- E3: Simulated workers with configurable processing rate, network delay and disconnection; compare fixed tiles/fixed-batch pull first. Use honest simulation labels; build event logs and throughput from committed results. Add host-only baseline using same kernel/runtime and parameters, same host limits. No fabricated gains. Keep algorithm and metrics documented.
- E4: Integrate networking fake-engine port replacement after unit tests; verify one real external browser computation then multi-device rendering. Lead owns cross-module integration PR and any needed schema/root CI updates. Use API contract and actual worker runtime; coordinator stays single process. Do not count duplicate results as progress. Store result once; test SQLite restart recovery with networking member later.
- E5: Adaptive scheduler chooses batch size/offloading based on measured throughput/overhead/reliability; near completion decrease batch size. Requires approved batch schema changes; first use v1 single tile protocol. Compare with fixed-batch/round-robin/static baselines under controlled conditions, repeat experiments, report median/variability and limitations. Mandatory real fractal + Monte Carlo (after approved protocol expansion), dynamic join/leave, failure recovery, result correctness. Ray tracing, WebGPU, WASM and video are optional stretch. Preserve research evidence under benchmarks/ without credentials/personal data.

## 5. Testing and integration gate

```powershell
.\.venv\Scripts\python.exe -m pytest tests/engine -q
.\.venv\Scripts\python.exe -m pytest -q
npm.cmd test
.\.venv\Scripts\python.exe -m benchmarks.scheduler_demo
```

Engine directory tests command valid after creating tests. Review teammate PR changed files, scope status, test logs, run commands and evidence. Update CI to run new module tests/builds after their scripts are ready. No one waits for other lanes: fake engine for network, mock adapter for UI, runtime standalone, simulated workers for engine. At each milestone require reproducible source on remote, clear known bugs, next steps, no local-only dependency. If a teammate misses two agreed checkpoints, contact them and reassign. To take over: `git fetch origin`, create new feature branch from main, inspect teammate branch and cherry-pick selected commits or create branch from their remote tip (never overwrite theirs), run tests, create lead-owned PR. Preserve credit. Keep optional features deferred in rescue MVP.

## 6. Copy this prompt to your coding AI

Act as senior distributed systems engineer for SWARM, architecture V2.1. Inspect current repo/branch, README, protocol schema/fixtures, engine leases, tests and team integration contract. Lead owns engine, scheduler, result aggregation, recovery, integration, CI and shared contracts. Build a deterministic job lifecycle and engine service with stable tile IDs, one-slot pull assignment, server-monotonic task leases, strict result validation, retry/stale/duplicate handling, cancellation and correct image aggregation. Use simulated workers and fake transport first; add tests for every transition, compare host-only and distributed correctness, later benchmark adaptive scheduling against fixed baselines. Do not rewrite teammate modules without an explicit takeover; coordinate changes through lead PR. Maintain existing M0 health/reference/playground. Explain each PowerShell command, keep small commits, verify every stage and report failures honestly. No arbitrary code upload, OS-wide GPU/CPU pooling, fake speedups or mandatory WebGPU/video. Work on feat/engine-job-lifecycle after onboarding PR merged; stop at first fully tested engine lifecycle before physical integration. Preserve ability to take over any module using remote commits and documented tests.
