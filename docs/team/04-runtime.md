# Member 4 — Browser compute runtime and algorithms

Your mission: make real calculations run inside phones/laptops through Web Workers, without blocking their UI. You own the computational kernel and its local execution lifecycle; the networking member transports tasks and the lead allocates them. CPU is mandatory; WASM and GPU are optional later. Do not claim GPU pooling or speedup before measured tests.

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
git switch -c feat/runtime-browser-execution
git status
```

If continuing an existing branch, use `git switch feat/runtime-browser-execution` instead of `-c`. Never reset, force push, directly push main, or merge your own PR. Use new small feature branches for subsequent milestones. One owner per issue. Before each work session, `git fetch origin`; integrate main by `git merge origin/main` on your feature branch only. Resolve conflicts in owned files; ask lead for shared files.

## 2. Daily delivery routine

After implementing and testing a small coherent change:

```powershell
git status --short
git diff
.\.venv\Scripts\python.exe scripts/check_scope.py --lane runtime
git add <YOUR_EXPLICIT_CHANGED_PATHS>
git diff --cached --stat
git commit -m "feat(runtime): describe actual change"
git push -u origin feat/runtime-browser-execution
```

Replace `<YOUR_EXPLICIT_CHANGED_PATHS>` with real relative paths; do not paste it literally. Push frequently, preferably each working day. Create a draft pull request from your feature branch to `main`, mention the issue, and update it with tests, screenshots/logs, known problems, run commands and next step. The lead reviews and merges only after CI and scope checks pass. If outside-scope files appear, stop; preserve your work and ask lead to move shared changes into a separate lead-owned PR. Don't circumvent the check. If you need help, include exact error output, branch, commit and what you tried. Do not report simulated benchmark values as measurements.

## 3. Assigned scope

Allowed paths: `packages/worker-runtime/`, `packages/compute-kernels/`, `tests/runtime/`, `tests/js/kernel.test.mjs`, `docs/modules/runtime/`. Do not edit schema, fixture data, API, engine, UI, root dependencies, CI or approved HTML. First issue: M1-RT — Deterministic CPU runtime and cancellation. No extra package required for the first milestone; use native JavaScript modules, Web Workers and Node test runner. Use existing `mandelbrot.mjs` as reference. Current worker.mjs imports `../kernels/mandelbrot.mjs` because FastAPI mounts `/runtime` and `/kernels`; preserve this served route, do not assume file:// works. If runtime tests need alternate module resolution use injected worker factory or a local HTTP harness; don't edit backend routing yourself.

## 4. Implement in order

- R1: Read kernel, worker, playground and existing tests. Verify kernel input limits: image up to 8192 at kernel level, tiles <=64x64, iterations <=4096, safe integers and bounds. M1 host limits 2048 as contract. Keep deterministic viewport and pixel centers. Run local playground and compare known fixture `[1,1,1,1]`. Add tests for edge tile, invalid geometry, maximum iteration cap, split invariance and known sample. Do not change established numeric semantics without lead approval.
- R2: Implement `runtime.mjs` with `createRuntime()` matching integration contract. `run(assignmentPayload)` validates `mandelbrot.v1` and geometry, starts one dedicated module worker, passes input, returns Promise with JSON-compatible `iterations` and measured compute_ms. Keep main thread responsive. Do not execute arbitrary code received from network. Reject unknown kernel and concurrent runs at M1. Translate typed array with Array.from before wire use. Do not import WebSocket in runtime.
- R3: `stop()` terminates active worker, clears handlers and rejects pending promise; late results must be ignored using generation/identity guard. Ensure error path terminates worker. Test cancellation, repeat start/stop, busy state, error recovery, no result after stop. Consider injected worker factory in unit tests so Node tests can exercise lifecycle without real browser. Keep one worker slot by default. No system-level CPU percentage promise, no background computation after leave.
- R4: Implement automatic benchmark using fixed 64x64, max_iterations 512 tile, measured performance.now timing. Benchmark only after explicit participation consent in real UI; standalone harness starts on Compute/Benchmark action. It is a local measurement, not speedup. Report elapsed time and pixels; v1 wire protocol has no benchmark field, do not add it. Coordinator estimates throughput from actual task results. Use conservative one slot; test on laptop and real Android/iPhone if available in foreground, compare outputs, record browser/device/OS, no battery/temperature claim without measurement. Stop if device becomes too hot.
- R5: Add standalone runtime playground controls Compute, Benchmark, Stop, clear results/error. Keep existing reference `/runtime/playground.html` functional. Test actual physical device when network member provides approved LAN access; you can develop locally first. Provide test commands, results, limits and examples in `docs/modules/runtime/README.md`.
- R6 (later issue): deterministic Monte Carlo kernel with independent seeded streams, explicit integer PRNG, reproducible aggregate and split-invariance tests. Do not send it over v1 protocol until lead approves schema/version changes. Rust/WASM only after CPU correctness; ask lead before installing Rust or altering toolchain. WebGPU requires secure context and compatible browser/GPU; optional separate investigation, CPU fallback mandatory. Video and arbitrary applications excluded.

## 5. Run tests

```powershell
npm.cmd test
node --test tests/runtime/*.test.mjs
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m uvicorn apps.coordinator.main:app --host 127.0.0.1 --port 8000
```

The second command is applicable once your new runtime test files exist. Ask lead to include that path in CI. Open http://127.0.0.1:8000/runtime/playground.html. Compute, stop, restart and benchmark; inspect browser console. Unit evidence: deterministic output and geometry validation; runtime lifecycle evidence: responsive tab, real timing, stop and no late results. Physical phone evidence at LAN gate; if phone is unavailable explicitly mark pending, do not use desktop emulation as physical proof.

## 6. Copy this prompt to your coding AI

You are the browser compute-runtime developer for SWARM. Read README, docs/team/04-runtime.md, docs/team/integration-contract-v1.md, packages/protocol/worker-message.schema.json, packages/compute-kernels/mandelbrot.mjs, packages/worker-runtime/worker.mjs and playground. Work only on feat/runtime-browser-execution and owned runtime/kernel/test/docs paths. Keep existing deterministic Mandelbrot semantics. Implement native Web Worker runtime.mjs with createRuntime, run, stop, benchmark as agreed; validate assignments, use one slot, return plain JSON-compatible numeric arrays and real timing, stop safely and ignore late results. Test using injectable worker factory and browser playground. No WebSocket, database, scheduler, React redesign, arbitrary code execution or schema edits. No paid services. Explain each command for a beginner, run tests after each change, document browser/physical device evidence and known limitations, push small commits and draft PR. Stop after real CPU runtime and cancellation for lead review; Monte Carlo, WASM and GPU are later issues. Never change other modules or push main.
