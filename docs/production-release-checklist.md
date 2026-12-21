# SWARM production release checklist

**Planning baseline — 20 December 2026**

SWARM, Shared Workload Acceleration through Resource Mobilization, lets a
host pool consenting browser workers. A supported application submits a
compatible workload through the job API. SWARM dispatches tasks to the
connected CPU and WebGPU workers, recovers unfinished work, and returns the
result with a verification status. A worker joins once and can contribute to
successive jobs. Keep that workflow central to the release.

## 1. Release gates

| Release | Who uses it | Gate |
| --- | --- | --- |
| **Invite-only LAN beta** | Known testers on a trusted Wi-Fi network, each using a private coordinator | Clean install, reliable queue and recovery, bounded resource use, verified outputs, contributor controls, and support instructions |
| **Invite-only internet beta** | Known contributors on separate networks, with a trusted relay operator | All LAN gates plus a signed-off relay build, HTTPS/WSS staging, a real mobile-data test, revocation, session isolation, monitoring, and rollback |
| **Public production** | External users within a published support and workload envelope | A successful pilot, a repeatable release and incident process, appropriate data protections, and adequate capacity for the expected audience |
| **Shared hosted or paid product** | Separate customers using a shared service or paying for access | Customer isolation, per-customer quotas and usage records, access and billing lifecycle if offered, and a defined support and data-handling policy |

- [ ] Agree on the first release's audience and whether it includes LAN only or also private internet invites.
- [ ] Choose one initial developer integration. A local application or CLI should submit an allowlisted job and receive a useful output while the pool is already connected.
- [ ] Publish the supported platforms, workload sizes, worker counts, backends, network modes, and data rules for that release. Advertise acceleration through integrated kernels.
- [ ] Give each gate an owner and a reviewer. Mark it passed when the release build meets the pass criteria. Record the reason and impact for each deferred item.

## 2. Current baseline

| Area | Evidence available | Evidence still needed |
| --- | --- | --- |
| Installed coordinator | The Windows wheel started from outside the checkout and served the host and contributor pages, runtime assets, and health checks. The test environment reused existing runtime dependencies. | Fresh dependency install on supported platforms, a complete installed job, and a green package CI run on the release commit |
| Automated regression | The December 20 Windows checkout passed 126 Python tests and 47 JavaScript tests after the retention review. The trusted WebSocket TLS test was skipped on Windows. An earlier full run had an intermittent fixed-batch worker-join failure. | Stable repeat runs and the trusted TLS case on the release CI platform |
| Physical CPU and GPU | Two physical LAN sessions completed on `0.2.1rc1` (20–21 Dec 2026: consecutive API jobs, mid-job iPhone disconnect/reassignment `3e724ff3…`, `512 × 512` check, and 24-run `1024 × 1024` 4-mode rotated benchmark) plus **`0.2.1rc2` iPhone XR Safari background/lock lifecycle check** (21 Dec 2026) — **100% `reference_matched`, zero duplicate commits, zero fallback** (Section 10). | Automated browser screenshots, physical convolution WebGPU test, live-browser restart, and mobile-data relay run |
| Queue, API and developer tools | Process-level tests verify restart recovery and persisted deadlines. `examples/lan_pilot_workflow.py` passed end-to-end outside the checkout against the installed `0.2.1rc1` wheel with a scoped API token, two consecutive `monte-carlo.v1` jobs on the same contributor session, SSE progress, queued-job cancellation, older-result lookup, and confirmed no auto-retry on `submit()` timeout (`docs/lan-pilot-quickstart.md`). | Idempotency keys (if automatic retries are ever desired) and API limit soak tests |
| Workloads | Mandelbrot and Monte Carlo have physical evidence. Image convolution has CPU reference parity and mock WebGPU coverage. | Physical GPU evidence for any additional workload advertised with WebGPU support |
| Internet relay | The isolated loopback relay passed basic asset, isolation, and WebSocket checks. | The complete browser module tree in the Docker image, Docker smoke test, HTTPS staging, and cross-network contributor evidence |

The latest release work is in the local working tree. Match release evidence
to the eventual candidate commit and artifact. See the [benchmark evidence](research/webgpu-monte-carlo.md),
[integration API](integration-api.md), and [existing readiness assessment](commercial-readiness.md).

## 3. Engine correctness and recovery

- [x] **Restore the entire queue on startup.** The coordinator restores the started job and pending queue together and rebuilds the active report and scheduler. SQLite preserves IDs, priorities, committed tiles, retry counts, backend requirements, verification settings, and activation/deadline timestamps (`activated_at`, `deadline_at`). Recovery recognizes claims stored by older versions and migrates databases without the activation columns.
- [x] **Cover the restart path through the API.** Process-level regressions stop the coordinator while job A has a committed tile and an unfinished assignment (resuming A, running C before B, verifying all three outputs) and while job A has an explicit deadline (retaining `deadline_at`, expiring with no workers connected, and promoting B).
- [x] **Exercise terminal transitions through the live coordinator.** Tests cover completion, active and queued cancellation, deadline expiry without worker traffic, retry exhaustion, and worker-loss grace. A lone contributor finishes the next queued job on its existing socket after the active job is cancelled. A queued job that loses its GPU worker starts its grace period at promotion. Failed and cancelled jobs remain queryable after a SQLite restore.
- [x] **Define what happens when capacity is unavailable.** Empty or incompatible new submissions return HTTP `409`; active unpaused jobs (including `webgpu`-required jobs left with CPU-only workers) wait through a 60-second grace period exposing `worker_loss_grace_seconds`, resume on compatible reconnect, or fail and promote the next job on expiry. The host dashboard now displays `worker_loss_grace_seconds` countdown while waiting for compatible workers.
- [x] **Make deadlines progress independently of worker traffic.** A coordinator lifespan maintenance loop enforces explicit deadlines, task leases, retry exhaustion, and worker-loss grace every 0.25 s even when zero workers are connected or sending messages, and stops cleanly on shutdown. Deadlines exclude queue wait, continue during pause, use monotonic time live, persist `activated_at`/`deadline_at` across restart, and fall back to `created_at + deadline_ms` for legacy active rows. Pause clears the worker-loss grace timer; resume starts a fresh 60 s grace when no compatible worker is connected. Documented in [integration API](integration-api.md#deadlines-pause-restart-and-worker-loss) and verified by unit, `TestClient`, and process-restart tests.
- [ ] **Keep result commits consistent under retries.** Exercise normal completion, resubmission after a lost acknowledgment, worker disconnect, and the scheduler using a backup attempt. Count each tile once. Compare the final output to a separate reference.
- [x] **Preserve requested verification after restart.** The chosen policy and successful spot-check count are persisted. Restart coverage exercises the policy for both a resumed job and a restored queued job.
- [ ] **Cover queue order and availability.** Check equal-priority order, cancellation and promotion under concurrent submissions, and whether a stream of high-priority work can leave lower-priority jobs waiting indefinitely. Set the policy before promising fairness.
- [ ] **Keep worker participation independent of jobs.** Exercise back-to-back jobs through the API with the same worker sessions. Confirm that idle workers stop computing and that a contributor can stop during a job.

**Pass criteria.** A process-level test on a temporary database proves
recovery, automatic queue promotion, and correct output. Attempts, progress,
and result status agree in the API, stored job state, and report. Include the
test log and the job IDs in the release evidence.

## 4. Sustained performance and resource allocation

- [x] **Turn the scaling benchmark into a queue test.** `benchmarks.queue_load` runs the installed coordinator with real HTTP submissions, Node workers over WebSockets, and a temporary SQLite database. It compares both reported and downloaded digests with independent references and confirms that the queue drains.
- [ ] **Exercise the initial capacity envelope.** Start with one through four logical workers, reflecting the current default cap, and include two logical workers on one participant. Run at normal capacity and check that work and connections over the configured limits receive clear responses. Increase published limits only after testing the wider range.
- [ ] **Use a small, larger, and sustained workload.** Include a quick reference case, a heavier compute-bound case such as the existing 1024 × 1024 Monte Carlo reference at 4096 samples per cell, and an input-heavy case that surfaces transfer and storage costs. The 30-minute sustained queue run with worker disconnect and recovery is complete (recorded below); an input-heavy case and final pilot sizing remain open.
- [ ] **Run under changing conditions.** Mid-tile worker disconnect, survivor reassignment, and reconnect recovery are verified in the 30-minute run below. A slow worker, late-join ramp, GPU initialization or device-loss failure, and extra-slot cap checks remain open.
- [x] **Compare scheduler policies under the same load.** Controlled installed-coordinator loopback CPU comparison completed for `single`, `fixed`, and `adaptive` (2 Node CPU workers, `depth=4`, fixed 12-job sequence, rotated order, `n=3`, disposable SQLite DBs, plus one 4-worker `adaptive` check). Results recorded below; `adaptive` stays the default pending multi-device GPU, iPhone, slow-worker, and relay comparisons.
- [ ] **Break down the cost.** The checkout now records protocol decoding, tile validation, reference spot checks, and SQLite tile write time separately in [worker result timings](integration-api.md#worker-result-timings). Capture those fields with existing assignment gaps, worker compute, queue wait, elapsed time, contributions, retries and storage growth on a representative run. Coordinator CPU and memory, lease writes, and final output storage remain separate measurements.
- [ ] **Identify the limiting resource before optimizing.** The `--compare-storage` loopback profile isolates persistence for a fixed workload. In the first checkout run (`dist/storage-profile-d9a808cf.json`), one Node CPU worker processed the same 256 × 256 Monte Carlo workload at 1,024 samples with adaptive scheduling. All 12 downloads matched the reference. Across five alternating measured pairs, in-memory elapsed time was 0.609 s median (0.563–0.968 s) and SQLite was 1.375 s (1.297–2.203 s). Median worker compute stayed near 0.432 s in both arms. SQLite tile writes accounted for 420.5 ms of the 461.5 ms median result processing time in the persistent arm. The queue-load tests ran briefly during the profile command. Treat these numbers as a one-machine CPU loopback baseline. Profile lease writes and final output storage before selecting a transaction or connection change. Preserve durability and rerun recovery checks after any optimization.
  - **Tile connection reuse:** the coordinator now reuses one connection on its event-loop thread for claims and tile commits. Each transaction still commits independently. A second five-pair CPU loopback run (`dist/storage-reused-397390ab.json`) yielded a 0.594 s in-memory median (0.563–0.672 s), a 0.797 s SQLite median (0.672–0.906 s), and 52.2 ms median SQLite tile-write time. All 12 outputs again matched the reference. The report lists primary database and WAL bytes separately, since loopback subprocesses are terminated after sampling. Rollback, restart recovery, and single-commit regression checks passed. A release-candidate WebGPU comparison and separate final-storage measurement remain open.
- [ ] **Keep binary transport measurements in context.** The `SWB1` codec benchmark measures payload size and decode cost. If browser binary upload helps the end-to-end result, implement capability negotiation, keep a compatible JSON path, and rerun correctness and sustained-load checks.
- [ ] **Define measurable release limits.** Set the acceptable delay for queued jobs, cancellation and recovery, and the supported storage and concurrency budgets after the first baseline. Record median and worst observed times and use percentiles where the sample count supports them.

**Pass criteria.** The sustained run drains the queue at the documented
capacity, produces every expected output, stays within the resource budget,
and returns to idle. The evidence identifies where time goes and gives the
team a measured reason for any default scheduling changes.

### Installed-wheel CPU baseline

Run from outside the source checkout with the candidate wheel installed and
Node.js available. The runner binds an ephemeral loopback port and defaults
to two workers and at most four outstanding jobs. Every fourth submission
uses the 64 × 64 Monte Carlo reference. The remaining jobs use the selected
size and reference sample count.

```powershell
python -I -m benchmarks.queue_load cpu-queue.json --jobs 12 --seconds 45
```

The Windows baseline used adaptive scheduling and two Node CPU workers.
It submitted 50 jobs in total, including 13 at 64 × 64 with 64 samples per
cell and 37 at 256 × 256 with 1024 samples per cell. All downloads matched
their references. The queue peaked at three waiting jobs and drained in
48.484 s including the 45-second submission window. The median time in
the queue was 2.459 s, the median coordinator execution time was 1.007 s,
and the median from submission to a verified download was 4.039 s.
The SQLite database was 10,620,928 bytes at the end of the run.

The report records per-job timings and worker contributions. The aggregate
medians combine two workload sizes. This is a CPU loopback baseline with
locally installed dependencies reused by the wheel test environment.

A separate two-job run queued the 1024 × 1024 reference at 4096 samples
per cell behind the small reference job. The larger grid took 32.953 s
of coordinator execution and 33.938 s from submission to verified download.
The two CPU workers committed 129 and 127 tiles respectively. Both
downloads matched their references, and the queue drained in 33.97 s.

### Controlled scheduler comparison (installed wheel, loopback CPU)

The prior baseline in `dist/queue-check-b88660f95d784a2596e3273701f1d7af/`
(`cpu-queue.json`, 50 jobs; `cpu-queue-1024.json`, 2 jobs including
1024 × 1024) is preserved unchanged.

This comparison ran `benchmarks.queue_load` against the freshly built
wheel installed in a separate virtual environment outside the checkout,
with a disposable SQLite database per run (`TemporaryDirectory` inside
`queue_load.py`). All evidence files stay local under the gitignored
`dist/scheduler-comparison-20261220-1046/` directory.

Environment:
- OS / CPU / RAM: Windows, `AMD Ryzen 7 7435HS` (8 cores / 16 logical
  processors), `23.7 GB` RAM
- Tooling: Python `3.12.10`, `uv 0.13.13`, Node.js `v24.14.0`
- Wheel: `dist/scheduler-comparison-20261220-1046/swarm_platform-0.2.0-py3-none-any.whl`
  (SHA-256 `0D712263DCC0036086260834677534FC06EF4AFE6B38B29318C90FCC111EA3F2`)
- Installed packages: `swarm-platform 0.2.0`, `fastapi 0.168.3`,
  `uvicorn 0.58.0`, `pydantic 2.14.4`, `starlette 1.11.2`,
  `jsonschema 4.26.0`, `websockets 17.4`, `qrcode 8.3.1`
- Isolated venv: `%TEMP%\swarm-sched-venv-20261220-1046`
- Working directory: `%TEMP%\swarm-sched-work-20261220-1046`

Exact build, install, and verification commands:

```powershell
$id = "20261220-1046"
$wheelDir = "D:\SWARM\SWARM-Foundation\dist\scheduler-comparison-$id"
$venvDir = "$env:TEMP\swarm-sched-venv-$id"
$workDir = "$env:TEMP\swarm-sched-work-$id"
New-Item -ItemType Directory -Force -Path $wheelDir, $workDir | Out-Null
Set-Location D:\SWARM\SWARM-Foundation
uv build --wheel --out-dir $wheelDir
$whl = (Get-ChildItem "$wheelDir\*.whl" | Select-Object -First 1).FullName
uv venv $venvDir --python 3.12
uv pip install --python "$venvDir\Scripts\python.exe" --cache-dir "D:\SWARM\SWARM-Foundation\dist\uv-cache" $whl
Set-Location $workDir
& "$venvDir\Scripts\python.exe" -I -c "import apps.coordinator.server as s, benchmarks.queue_load as q, swarm; print('WHEEL_SERVER=', s.__file__); print('WHEEL_QUEUE=', q.__file__); print('WHEEL_SWARM=', swarm.__file__)"
& "$venvDir\Scripts\python.exe" -I -c "import importlib.metadata as m; print({p: m.version(p) for p in ('swarm-platform','fastapi','uvicorn','pydantic','starlette','jsonschema','websockets','qrcode')})"
Get-FileHash $whl -Algorithm SHA256 | Select-Object Hash,Path
```

Exact benchmark commands (rotated order across rounds 1–3, then one
4-worker `adaptive` check):

```powershell
$id = "20261220-1046"
$outDir = "D:\SWARM\SWARM-Foundation\dist\scheduler-comparison-$id"
$py = "$env:TEMP\swarm-sched-venv-$id\Scripts\python.exe"
$workDir = "$env:TEMP\swarm-sched-work-$id"
Set-Location $workDir

$schedule = @(
    @{round=1; mode="single"},
    @{round=1; mode="fixed"},
    @{round=1; mode="adaptive"},
    @{round=2; mode="fixed"},
    @{round=2; mode="adaptive"},
    @{round=2; mode="single"},
    @{round=3; mode="adaptive"},
    @{round=3; mode="single"},
    @{round=3; mode="fixed"}
)
foreach ($entry in $schedule) {
    $out = Join-Path $outDir "r$($entry.round)-$($entry.mode)-w2.json"
    & $py -I -m benchmarks.queue_load $out --mode $entry.mode --workers 2 --depth 4 --jobs 12 --size 256
}
& $py -I -m benchmarks.queue_load (Join-Path $outDir "check-adaptive-w4.json") --mode adaptive --workers 4 --depth 4 --jobs 12 --size 256
```

Workload and correctness:
- Fixed 12-job sequence on every run:
  `[64, 256, 256, 256, 64, 256, 256, 256, 64, 256, 256, 256]`
  (3 × `64 × 64` at 64 samples/cell, 1 tile each; 9 × `256 × 256` at
  1024 samples/cell, 16 tiles each; 147 tiles total per run), `depth=4`.
- All 10 runs exited `0`, drained the queue (peak queue `3`, `wal_bytes=0`),
  recorded no `failure` field, and verified 12/12 downloaded outputs against
  `MONTE_CARLO_REFERENCES` (120/120 total; single unique SHA-256 per grid
  size across all runs). Summary file:
  `dist/scheduler-comparison-20261220-1046/summary.json`.

Two-worker summary (median and min–max range across `n=3` runs per mode;
all-job columns aggregate the 36 jobs per mode):

| Mode (`workers=2`) | Total drain time (s) | Queue wait, run medians (s) | Queue wait, all 36 jobs (s) | Submit-to-download, run medians (s) | Submit-to-download, all 36 jobs (s) | DB bytes (`WAL=0`) |
| --- | --- | --- | --- | --- | --- | --- |
| `single` | **13.469** (11.750–14.453) | 2.5393 (2.2703–2.8527) | 2.3814 (0.0000–4.9519) | 4.3200 (3.7110–4.8830) | 4.2965 (0.3910–5.7030) | 2,621,440 (2,617,344–2,621,440) |
| `fixed` | **9.437** (9.000–10.984) | 1.8124 (1.7899–1.8686) | 1.8471 (0.0000–3.7077) | 2.8990 (2.8670–2.9685) | 2.9295 (0.3910–5.1250) | 2,613,248 (2,613,248–2,613,248) |
| `adaptive` | **11.000** (9.375–12.672) | 1.8669 (1.4439–2.0512) | 1.8476 (0.0000–4.7460) | 3.4845 (2.6410–3.8200) | 3.3440 (0.3590–5.1720) | 2,621,440 (2,617,344–2,621,440) |

Four-worker `adaptive` check (`check-adaptive-w4.json`, `workers=4`,
`depth=4`, 12 jobs): drain **12.000 s**; queue wait median **1.4603 s**
(0.0010–3.6857 s); submit-to-download median **4.1400 s** (0.6720–4.9840 s);
median job elapsed `0.8280 s`; peak queue `3`; DB `2,625,536` bytes (`WAL=0`);
contributing workers per job `[1, 4, 4, 4, 1, 4, 4, 4, 1, 4, 4, 4]`.

Per-run evidence (`dist/scheduler-comparison-20261220-1046/`):

| File | Mode | Workers | Drain (s) | Median queue (s) | Max queue (s) | Median submit-to-download (s) | Max submit-to-download (s) | Median job elapsed (s) | DB bytes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `r1-single-w2.json` | `single` | 2 | 14.453 | 2.8527 | 4.6129 | 4.8830 | 5.1400 | 0.9765 | 2,621,440 |
| `r2-single-w2.json` | `single` | 2 | 11.750 | 2.2703 | 4.5837 | 3.7110 | 5.1870 | 0.8440 | 2,621,440 |
| `r3-single-w2.json` | `single` | 2 | 13.469 | 2.5393 | 4.9519 | 4.3200 | 5.7030 | 0.8905 | 2,617,344 |
| `r1-fixed-w2.json` | `fixed` | 2 | 9.437 | 1.8124 | 3.0809 | 2.8670 | 3.4060 | 0.8120 | 2,613,248 |
| `r2-fixed-w2.json` | `fixed` | 2 | 9.000 | 1.7899 | 3.1056 | 2.8990 | 3.4840 | 0.7970 | 2,613,248 |
| `r3-fixed-w2.json` | `fixed` | 2 | 10.984 | 1.8686 | 3.7077 | 2.9685 | 5.1250 | 0.8595 | 2,613,248 |
| `r1-adaptive-w2.json` | `adaptive` | 2 | 11.000 | 2.0512 | 2.9246 | 3.4845 | 3.9380 | 0.9375 | 2,617,344 |
| `r2-adaptive-w2.json` | `adaptive` | 2 | 12.672 | 1.8669 | 4.7460 | 3.8200 | 5.1720 | 0.8670 | 2,621,440 |
| `r3-adaptive-w2.json` | `adaptive` | 2 | 9.375 | 1.4439 | 3.6559 | 2.6410 | 4.3750 | 0.6875 | 2,621,440 |
| `check-adaptive-w4.json` | `adaptive` | 4 | 12.000 | 1.4603 | 3.6857 | 4.1400 | 4.9840 | 0.8280 | 2,625,536 |

Dispatch and timing observations (for the 9 × `256 × 256` jobs = 144 tiles/run):
- `single` and `adaptive` both dispatched batch size `1` (144 dispatches);
  `fixed` dispatched batch size `4` (36 dispatches).
- In `apps/coordinator/engine/scheduler.py`, `TARGET_SECONDS = 0.040` and
  `preferred = max(1, math.floor(TARGET_SECONDS / estimate))`. Because
  loopback tiles ran at `44.6–62.9 ms` average `in_flight_ms` per tile
  (`35.2–45.0 ms` `reported_compute_ms` per tile), `adaptive` stayed at
  batch size `1` on every run.
- Per-tile compute stayed similar across the 2-worker modes (`single`
  `41.3–43.6 ms`, `fixed` `39.3–44.5 ms`, `adaptive` `35.2–45.0 ms`), while
  total `between_assignments_ms` dropped from `5,780–8,790 ms` (`single`)
  and `4,753–6,172 ms` (`adaptive`) to `1,237–1,430 ms` (`fixed`) because
  4-tile batches amortized dispatch gaps (`result_processing_ms` per dispatch
  was `114.2–148.1 ms` for `fixed` vs `27.3–32.6 ms` for `adaptive` and
  `33.3–44.1 ms` for `single`).
- With 4 local CPU workers (`check-adaptive-w4.json`), `reported_compute_ms`
  per tile was `46.1 ms`, while contention raised `non_compute_in_flight_ms`
  to `79.2 ms/tile` (vs `9.4–17.9 ms/tile` at 2 workers) and `in_flight_ms`
  to `125.2 ms/tile` (total `between_assignments_ms` `9,345 ms`).

Decision: **keep `adaptive` as the default scheduler**. On this single-host
2-worker CPU loopback run, `fixed` achieved the lowest median drain time
(`9.437 s` vs `11.000 s`, ~1.17× faster than `adaptive`; ~1.43× faster than
`single`), but `adaptive`'s best run (`9.375 s`) overlapped `fixed`'s range
(`9.000–10.984 s`), `n=3` loopback runs do not capture heterogeneous
LAN/relay or slow-peer effects, and forcing 4-tile batches globally risks
straggler tail delays on real multi-device pools. Revisit `TARGET_SECONDS`
only after testing against real GPU, iPhone, and relay workers during
release-candidate verification.

### 30-minute queue run with worker disconnect and recovery

The earlier baseline (`dist/queue-check-b88660f95d784a2596e3273701f1d7af/`)
and scheduler comparison (`dist/scheduler-comparison-20261220-1046/`) are
preserved unchanged.

`benchmarks/queue_load.py` was extended with opt-in fault flags
(`--disconnect-worker`, `--fault-after-seconds`, `--reconnect-delay-seconds`)
while preserving default non-fault behavior and report keys. Unit tests live
in `tests/engine/test_queue_load.py` (`4 passed`). The updated wheel was
built and installed into an isolated venv outside the checkout:
- Wheel: `dist/soak-30m-20261220-1105/swarm_platform-0.2.0-py3-none-any.whl`
  (SHA-256 `BA76E59D40F72F9EC4ABE4DAAFA5BF4992F7FBB5EC84BECB301D758AB465754C`)
- Venv / working dir: `%TEMP%\swarm-soak-venv-20261220-1105` and
  `%TEMP%\swarm-soak-work-20261220-1105` (`python -I`, `swarm-platform 0.2.0`,
  `fastapi 0.168.3`, `uvicorn 0.58.0`, `pydantic 2.14.4`, `starlette 1.11.2`,
  `jsonschema 4.26.0`, `websockets 17.4`, `qrcode 8.3.1`, Python `3.12.10`,
  Node.js `v24.14.0`)
- Disposable SQLite temp directory (`TEMP`/`TMP`):
  `D:\SWARM\SWARM-Foundation\dist\soak-30m-20261220-1105\tmp` (cleaned up on
  exit)

Short checks (kept in evidence):
- First check (`short-fault-check.json`): verified fault recovery and 12/12
  outputs, but exited `1` with Windows `PermissionError: [WinError 32]` during
  `TemporaryDirectory` cleanup because `sqlite3.connect` was not closed via
  `contextlib.closing`.
- Fixed check (`short-fault-check-v2.json`): exited `0`, 12/12 verified,
  reassigned in `4.875 s`, outage `5.359 s`, SQLite confirmed `row_count=1`,
  `attempts=2`, `committed=1`, `result_bytes=8192`, returning worker committed
  `65` tiles across `9` jobs, `unexpected_worker_exits=0`.

Exact 30-minute command:

```powershell
$id = "20261220-1105"
$outDir = "D:\SWARM\SWARM-Foundation\dist\soak-30m-$id"
$tmpDir = Join-Path $outDir "tmp"
$py = "$env:TEMP\swarm-soak-venv-$id\Scripts\python.exe"
$workDir = "$env:TEMP\swarm-soak-work-$id"
$env:TEMP = $tmpDir
$env:TMP = $tmpDir
Set-Location $workDir
& $py -I -m benchmarks.queue_load (Join-Path $outDir "soak-30m-fault.json") --mode adaptive --workers 2 --depth 4 --jobs 12 --seconds 1800 --size 256 --disconnect-worker --fault-after-seconds 60 --reconnect-delay-seconds 2
```

30-minute results (`dist/soak-30m-20261220-1105/soak-30m-fault.json`,
exit `0`, zero failures):
- Runtime: `1803.250 s` (30 m 03.25 s run / 30 m 13 s command wall time),
  queue drained (`coordinator_queue_depth=0`, `active_job_id=null`)
- Jobs: `2,058` submitted, `2,058` completed, `0` failed (`515` × `64 × 64`
  at 64 samples/cell + `1,543` × `256 × 256` at 1024 samples/cell;
  `2,058/2,058` downloaded digests matched `MONTE_CARLO_REFERENCES`,
  `2,058` results stored in SQLite)
- Tiles and retries: `25,203` tiles total, `0` uncommitted, `1` retried tile,
  `1` total retry attempt, `max_tile_attempts=2`, `unexpected_worker_exits=0`
- Queue depth: peak submission `queue_position=3` (`depth=4`); max sampled
  coordinator `queue_depth=2` across 32 samples
- Database growth: `57,344` bytes (0 jobs) → `13,774,848` bytes (64 jobs,
  `62.3 s`) → `241,364,992` bytes (1,128 jobs, `960.6 s`) →
  `440,082,432` bytes (`419.7 MiB`, 2,058 jobs, `1803.25 s`). Linear growth:
  `213,812 B/job` overall (`203.9 MiB` per 1,000 jobs; `214,336 B/job`
  initially). `wal_bytes=0` at end; 2 of 32 samples observed non-zero WAL
  (`32` bytes at `364.9 s`, `8,272` bytes at `1801.0 s`).
- Scheduler behavior: `adaptive` kept batch size `1` for all `24,689`
  `256 × 256` dispatches (`24,688` committed + `1` interrupted). Default
  remains `adaptive`.

Latency summary across all `2,058` jobs (seconds):

| Metric | Min | p50 | p95 | p99 | Max |
| --- | --- | --- | --- | --- | --- |
| Queue wait (all) | 0.0000 | 2.0653 | 3.8014 | 4.9593 | 23.0871 |
| Coordinator elapsed (all) | 0.0310 | 0.7970 | 1.7970 | 2.7350 | 13.5780 |
| Submit-to-download (all) | 0.3900 | 3.4060 | 5.0803 | 6.3505 | 30.1250 |
| Submit-to-download (`64 × 64`, `n=515`) | — | 3.3910 | 5.0198 | — | 23.6250 |
| Submit-to-download (`256 × 256`, `n=1543`) | — | 3.4060 | 5.1074 | — | 30.1250 |

Stability comparison: first 300 jobs submit-to-download p50 `3.8910 s` (max
`9.2970 s`) vs last 300 jobs p50 `3.7345 s` (max `5.2970 s`). One transient
host/queue stall occurred around job index `350`
(`21efad8ef098448482d8a2765e02e436`: queue `23.087 s`, elapsed `2.188 s`,
submit-to-download `30.125 s`) with no errors or retries.

Disconnect and recovery evidence:
- Faulted worker: `d5797334254e4acf8ede56346d144da7` (committed `387` tiles
  before disconnect; disconnected at `2026-12-20T05:38:53.579468+00:00`)
- Affected job: `b3065c8938a042c58f9c31d84c1a81f3` (`256 × 256`, elapsed
  `2.343 s`, SHA-256 `536bab12c9aea79a8f1b16f920027235b065a81e77d7638f9f7a5338c072b058`)
- Affected tile: `b3065c8938a042c58f9c31d84c1a81f3:128:64`
- Old attempt ID: `73d9e2f19b964c0bbd8e9d559b0cc3e2` (dropped before result)
- Surviving worker: `014d180f6da94bdda484c07f10845469` (committed `14`
  tiles during the outage; `12,608` tiles total)
- Replacement attempt ID: `16d121aed3b84b3994f86392ecbe482a` (assigned at
  `2026-12-20T05:38:54.408648+00:00`, time to reassignment **`0.828 s`**,
  committed at `2026-12-20T05:38:55.702299+00:00`)
- SQLite verification of interrupted tile: `row_count=1`, `attempts=2`,
  `committed=1`, `result_bytes=8192`
- Reconnected worker: `d12187c488414d2c95b123e59afd7eb6` (rejoined at
  `2026-12-20T05:38:56.010460+00:00`, outage `2.422 s`; first commit on job
  `db63d4946924438c995af001ef1966f6` tile `db63d4946924438c995af001ef1966f6:192:0`
  at `2026-12-20T05:38:56.088053+00:00`; `12,208` tiles committed across
  `1,744` jobs after reconnect; `387 + 12,208 + 12,608 = 25,203` tiles)

The final 300 jobs had a lower median latency than the first 300. The queue
drained successfully, with one transient latency spike during the run.
SQLite grew by approximately `204 MiB` per 1,000 jobs for this workload
mix. Peak process memory was not measured. The raw report predates the
review fix that encodes temporary database paths as read-only SQLite URIs,
including Windows paths containing `#` or `%`. GPU, iPhone, and public-relay
verification remain release-candidate checks.

The independently reviewed checkout passed a 12-job CPU loopback run with
one interrupted tile, 147 committed tiles and no failed jobs. The surviving
worker received a new attempt after 1.297 seconds and SQLite recorded one
committed row across two attempts. The reconnected worker committed 51 tiles.
Evidence is in `dist/swarm-review-20261220/current-source-short-fault-b6b706b8.json`.
This short run used the current source in an isolated Python environment.

## 5. Workload and API readiness

- [ ] **Freeze a small supported kernel catalog.** Publish each kernel's version, input contract, backend support, limits, output encoding, and verification method. Make API submission, kernel discovery, and SDK validation agree on the same bounds and error messages.
- [ ] **Define backend behavior per workload.** A CPU-only job reports CPU work. A WebGPU-required job needs compatible hardware and a clear failure or wait state when it is unavailable. Automatic mode can fall back to CPU and reports which backend actually contributed.
- [ ] **Check the bytes an application receives.** Download results through the API, compare them with the independent CPU reference or a known digest, and verify metadata such as shape, byte order, encoding, and verification status. For payload-based kernels, include a representative locally generated payload and boundary tiles.
- [ ] **Treat verification as part of the API contract.** Distinguish full reference matches, spot-checked results, structurally valid outputs, and verification failures in the API, reports, and UI. Choose a default appropriate for remote contributors and reject unsupported claims about unchecked outputs.
- [x] **Test the installed developer workflow end to end.** Verified `examples/lan_pilot_workflow.py` outside the checkout against the installed `0.2.1rc1` wheel (`50203977DC9E2C3618A9FF9A98E0C8D61FF7557FFB27FFE631FC02276219E1F3`) with a disposable SQLite DB (`dist/dev-workflow-0.2.1rc1-20261221-0057/workflow-evidence.json`). A scoped token (`resources:read`, `jobs:write`, `jobs:read`, revoked afterward) discovered the connected contributor (`aeec0d58…`), ran two consecutive `256 × 256` `monte-carlo.v1` jobs (`c5911a7a…`, `c10b295d…`) on the same worker session with `verify="spot_check"`, streamed SSE progress, downloaded and matched SHA-256 `536bab12c9aea79a8f1b16f920027235b065a81e77d7638f9f7a5338c072b058` (`reference_matched`), cancelled queued job `6a336b5a…` while active `bca7c45b…` completed, and re-fetched `c5911a7a…` identically afterward. Quickstart saved in [docs/lan-pilot-quickstart.md](lan-pilot-quickstart.md).
- [x] **Document safe timeout recovery.** Job submission still issues one HTTP `POST`. The current checkout supports [durable idempotency keys](integration-api.md#recover-a-submission-after-a-lost-response) and [bounded Python progress stream reconnects](integration-api.md#recover-a-progress-stream-after-a-disconnect). Loopback tests covered a dropped stream, a rejected credential, and exhausted reconnect attempts. Verification of the packaged workflow remains open.
- [ ] **Make one integration usable as a customer example.** The checkout now includes `swarm filter-frame` for processing an editor's exported PGM or PPM frame through the existing convolution kernel. A loopback test used the CLI, a real coordinator, and the Node CPU worker to produce the expected PPM bytes. Retrying under the same key left exactly one persisted job. The [integration guide](integration-api.md#filter-an-exported-frame) covers invocation, format, version compatibility, and recovery. Verify the packaged workflow with an already-paired contributor on the next candidate.
- [ ] **Qualify each advertised GPU workload.** Monte Carlo remains a useful reference. Image convolution is one optional test of an externally supplied input, with byte-for-byte CPU comparison if its GPU support ships. Add application-specific work, such as video processing, when there is a defined integration and a realistic benchmark.

**Pass criteria.** An external program drives two consecutive verified jobs
through the installed API while contributors stay connected. The examples,
catalog, and actual API behavior agree.

## 6. Packaging and release automation

- [x] Include the coordinator, schemas, browser pages, worker runtime, and kernel assets in the wheel. Add `swarm-host` and verify local startup from the installed wheel.
- [x] Add a CI job that builds the wheel, installs it in a separate environment, and checks entry points and browser assets outside the checkout.
- [ ] **Reconcile and review the working tree.** Inventory runtime changes and release docs. Review the intended release files and exclude local logs, old result dumps, databases, and credentials before creating the release commit.
- [ ] **Make the production dependency set repeatable.** Record the Python and Node versions used for their respective checks. Pin or constrain the build and runtime dependency sets for the candidate, run dependency checks, and make the release CI consume the same selected versions.
- [ ] **Run clean Windows and Linux checks for the supported roles.** Verify a Windows host install with fresh dependencies and no checkout on the import path. Verify relay packaging and trusted TLS on Linux. Confirm the shipped host and client commands can run a real job. Node.js can remain a development dependency if the installed coordinator and browser workers pass without it.
- [ ] **Fix documented test instability.** Re-run the fixed-batch WebSocket worker-join test in the full suite, diagnose intermittent failures, and verify the trusted TLS scenario on the CI platform that supports it. Record remaining platform-specific skips and the environment that covers each skipped path.
- [x] **Test upgrades and rollback.** Rehearsed end-to-end on Windows using isolated virtual environments outside the checkout, ephemeral loopback ports, and disposable SQLite databases (`dist/upgrade-rehearsal-20261220-2229/evidence.json`, `rehearse_upgrade.py`):
  - **Previous wheel:** `dist/soak-30m-20261220-1105/swarm_platform-0.2.0-py3-none-any.whl` (`0.2.0`, `125,592` B, SHA-256 `BA76E59D40F72F9EC4ABE4DAAFA5BF4992F7FBB5EC84BECB301D758AB465754C`).
  - **Candidate wheel:** `dist/upgrade-rehearsal-20261220-2229/swarm_platform-0.2.0-py3-none-any.whl` (`0.2.0`, `133,538` B, SHA-256 `793F712A75D050B02C2A9B3F9AE3CA8837C76CBB51CD16CB4A5B2AFD60943374`).
  - **Commands:** `uv build --wheel --out-dir dist\upgrade-rehearsal-20261220-2229`; `uv venv` + `uv pip install --cache-dir dist\uv-cache` into `%TEMP%\swarm-prev-venv-20261220-2229` and `%TEMP%\swarm-cand-venv-20261220-2229`; `rehearse_upgrade.py` (using `scripts/backup_db.py` for pre-upgrade backup).
  - **Phase 1 (previous wheel seed):** completed `ed78c66ca07848d986aa38930c71d785` (`64×64`, SHA-256 `25e54141...be809b`, `X-Verification-Status: reference_matched`), left `71207d29b3394aaf8cf0c72877c2cc1f` (`256×256`) running with `1/16` tiles committed, and queued `2b24badcdae74bf6bc8f0374bd579635` (`64×64`, priority `80`). Confirmed `jobs.spot_check_failures`, `jobs.expires_at`, `jobs.pruned_at`, and `job_results.verification_status` were absent.
  - **Phase 2 (backup):** `scripts/backup_db.py` produced a verified `81,920`-byte backup (`pre-upgrade-backup.sqlite3`, matching source size).
  - **Phase 3 (upgrade + restart):** Candidate migrated all 4 missing columns cleanly, served `ed78c66c...` with matching SHA-256, resumed `71207d29...` from `1/16` tiles under the same ID (`256×256`, SHA-256 `536bab12...72b058`, `reference_matched`), ran queued `2b24badc...` (`25e54141...`, `reference_matched`), completed new job `34e3a45750824945bcdeef8a71c9c6c3` (`reference_matched`), and persisted all 4 verified downloads across candidate restart.
  - **Phase 4 (rollback):** Restored `pre-upgrade-backup.sqlite3` to a fresh path (`rollback.sqlite3`), started the previous wheel, read `ed78c66c...` (`25e54141...`), resumed `71207d29...` (`1/16` → complete, `536bab12...`), ran `2b24badc...` (`25e54141...`), and completed new job `34b15a8a19b147789ed582afa2384865` (`25e54141...`).
  - **Observed minor gap (fixed in `0.2.1rc1`):** pre-existing `job_results` row `ed78c66c...` returned `X-Verification-Status: unverified` after migration on the unversioned `0.2.0` rehearsal wheel because `ALTER TABLE job_results ADD COLUMN verification_status DEFAULT 'unverified'` did not backfill from `jobs.verification_status`. Fixed in `apps/coordinator/engine/job_store.py` and verified below in `0.2.1rc1`.

### Release candidate `0.2.1rc1` & operator upgrade/rollback guide

Versions: Python `0.2.1rc1` (`pyproject.toml`, PEP 440), JavaScript `0.2.1-rc.1` (`package.json`, `packages/swarm-sdk/package.json`, SemVer 2.0). Earlier `0.2.0` rehearsal wheels and evidence remain intact under `dist/soak-30m-20261220-1105/` and `dist/upgrade-rehearsal-20261220-2229/`.

Artifact & tooling:
- Wheel: `dist/rc-0.2.1rc1-20261220-2248/swarm_platform-0.2.1rc1-py3-none-any.whl` (`133,801` B)
- SHA-256: `50203977DC9E2C3618A9FF9A98E0C8D61FF7557FFB27FFE631FC02276219E1F3`
- Previous wheel used in rehearsal: `dist/soak-30m-20261220-1105/swarm_platform-0.2.0-py3-none-any.whl` (`125,592` B, SHA-256 `BA76E59D40F72F9EC4ABE4DAAFA5BF4992F7FBB5EC84BECB301D758AB465754C`)
- Tooling: Python `3.12.10`, `uv 0.13.13`, Node.js `v24.14.0`, `fastapi 0.168.3`, `uvicorn 0.58.0`, `pydantic 2.14.4`, `starlette 1.11.2`, `jsonschema 4.26.0`, `websockets 17.4`, `qrcode 8.3.1`

Build, install, and smoke-check commands:

```powershell
$id = "20261220-2248"
$outDir = "D:\SWARM\SWARM-Foundation\dist\rc-0.2.1rc1-$id"
$venvDir = "$env:TEMP\swarm-rc-venv-$id"
$workDir = "$env:TEMP\swarm-rc-work-$id"
New-Item -ItemType Directory -Force -Path $outDir, $workDir | Out-Null
Set-Location D:\SWARM\SWARM-Foundation
uv build --wheel --out-dir $outDir
$whl = (Get-ChildItem "$outDir\*.whl" | Select-Object -First 1).FullName
uv venv $venvDir --python 3.12
uv pip install --python "$venvDir\Scripts\python.exe" --cache-dir "D:\SWARM\SWARM-Foundation\dist\uv-cache" $whl
Set-Location $workDir
& "$venvDir\Scripts\python.exe" -I D:\SWARM\SWARM-Foundation\scripts\check_installed_swarm.py
```

Verified evidence (`dist/rc-0.2.1rc1-20261220-2248/evidence.json`, `rehearse_rc.py`):
- **Installed smoke check:** passed (`Installed SWARM coordinator served health checks and browser assets.`).
- **Phase 1 (`0.2.0` seed):** completed `e4c10840288b4c9eb3514e9bdbd4b1fb` (`64×64`, SHA-256 `25e54141...be809b`, `reference_matched`), partial `bc0fa7350f334ae98fa8db113e6ab725` (`256×256`, `1/16` tiles committed), queued `2e52e501ba43462d82e7c105522cd78a` (`64×64`, priority `80`).
- **Phase 2 (backup):** `scripts/backup_db.py` produced verified `81,920`-byte `pre-upgrade-backup.sqlite3`.
- **Phase 3 (`0.2.1rc1` upgrade + restart):** migrated all 4 missing columns and backfilled `job_results.verification_status`. Legacy job `e4c10840...` returned `25e54141...be809b` with **`X-Verification-Status: reference_matched`** both immediately after upgrade and after candidate restart. Partial `bc0fa735...` resumed under the same ID (`1/16` → complete, `536bab12...72b058`, `reference_matched`), queued `2e52e501...` completed (`25e54141...`, `reference_matched`), new job `78aa0513a8fc446bb7a7c9f8e346393f` completed (`25e54141...`, `reference_matched`), and all 4 persisted identically across candidate restart.
- **Phase 4 (rollback to `0.2.0`):** restored `pre-upgrade-backup.sqlite3` to fresh `rollback.sqlite3`; `e4c10840...` readable (`25e54141...`), `bc0fa735...` resumed `1/16` → complete (`536bab12...`), `2e52e501...` completed (`25e54141...`), and new job `1589e12c1fac4239b40e08968630f799` completed (`25e54141...`).
- **Full suites:** `pytest -q -rs` → **`129 passed, 1 warning`** (`75.61 s`, `0` failed, `0` skipped; Starlette `anyio.abc.BlockingPortal` deprecation warning). `npm test` → **`47 passed, 0 failed`** (`0` skipped).
- **Independent candidate review:** matched the wheel hash and package metadata, verified all four saved SQLite files and their result digests, and repeated the smoke check outside the checkout. The installed wheel also served the original legacy digest and `reference_matched` header over loopback HTTP after migrating a fresh copy of the backup. The focused regression recheck passed two cases. Windows substituted the loopback TLS certificate on that recheck, so the trusted WSS case was skipped there.

Operator procedure (find DB, back up, upgrade, roll back):

1. **Find the database:** check the `SWARM_DB` environment variable in the coordinator shell or `.env` (default in `.env.example` is `swarm.sqlite3` in the host's working directory). If `SWARM_DB` is unset, the coordinator runs in memory only.
2. **Stop the host cleanly:** press `Ctrl+C` (or send `SIGTERM`) in the coordinator terminal so the lifespan handler closes active worker sockets (`1001`) and runs `PRAGMA wal_checkpoint(PASSIVE)`.
3. **Back up the database (WAL-safe):**
   ```powershell
   .\.venv\Scripts\python.exe scripts/backup_db.py "$env:SWARM_DB" ".\backups\swarm-pre-upgrade.sqlite3"
   ```
   Wait for `Backup verified: ...` before proceeding. Keep the previous wheel file intact.
4. **Upgrade:** install the verified candidate wheel into the host environment (`uv pip install <path-to-swarm_platform-0.2.1rc1-py3-none-any.whl>`) and restart `swarm-host` with the same `SWARM_DB`. Confirm `/readyz` returns `{"status":"ready",...}` and verify an existing completed job's `/api/v1/jobs/<id>/result` digest and `X-Verification-Status` header.
5. **Roll back if needed:** stop the candidate coordinator cleanly, restore `swarm-pre-upgrade.sqlite3` to a **fresh** path (e.g. `swarm-rollback.sqlite3` — do not overwrite the only copy), reinstall the previous wheel (`0.2.0`), set `SWARM_DB` to the restored path, and start the previous coordinator. Confirm `/readyz`, old job readability, and one new reference job.
  - **Independent review:** confirmed both wheel digests, SQLite integrity for the seed, backup, candidate, and rollback databases, and all stored output digests. The updated checkout uses the completed job's persisted verification outcome for legacy results carrying the default `unverified` value. On a disposable copy of the original backup, the migrated download returned `reference_matched` and the original 8,192-byte output digest. This correction was verified from source and postdates the rehearsed wheel.
- [ ] **Produce traceable artifacts.** Agree on the candidate version, commit, wheel digest, and relay image digest if used. Generate changelog entries and ship the same artifacts that passed acceptance. Test old loaded worker pages against the candidate or document a refresh requirement.

**Pass criteria.** A fresh supported environment installs the exact release
wheel, pairs a contributor, completes a reference job, and can recover its
stored history after an upgrade. CI publishes the test outcomes for that commit.

From the development checkout on Windows, run the existing regression and
isolated relay checks before assembling the candidate:

```powershell
.\.venv\Scripts\python.exe -m pytest -q -rs
pnpm test
.\.venv\Scripts\python.exe scripts/check_relay.py
```

Run `scripts/check_relay.py --docker` with Docker available and port 8090
free for the isolated container check. Build and install the wheel using the
[README](../README.md#install-the-lan-beta-from-a-wheel) instructions. In
the fresh environment, run `scripts/check_installed_swarm.py` with the
installed Python from outside the checkout. Use the queue and application
cases above to verify the installed build beyond the smoke check.

### Release candidate `0.2.1rc2`

- Wheel: `dist/rc-0.2.1rc2/swarm_platform-0.2.1rc2-py3-none-any.whl`, SHA-256 `31450DA2FC6CE8ADE4CAC894ADBC9FB4488924E810A8C100392108F485BB4596`.
- Built from a temporary source copy using Python 3.12.10 and cached setuptools 84.2.1. Installed outside the checkout using `uv pip install --offline --link-mode copy`. Dependency, startup, and shipped browser asset checks passed.
- Upgraded from the exact `0.2.1rc1` wheel against disposable SQLite data. The verified backup preserved the completed job, a job with one of 16 tiles committed, and a queued job. RC2 added the two idempotency columns, resumed the partial job, ran the queue, and preserved four verified downloads across restart. Restoring the backup and running RC1 again also passed. See `dist/rc-0.2.1rc2/rehearsal-4c127d2d/evidence.json`.
- Installed feature checks passed for frame filtering byte for byte through a Node CPU worker, same-key replay without a second job, and keyed submission recovery across coordinator restart. Source regression results were 132 Python tests and 47 JavaScript tests passed. The trusted WSS test was skipped on Windows because its loopback certificate was substituted.
- A 12-job installed-wheel recovery run on two loopback Node CPU workers verified all result digests and committed all 147 tiles. The worker disconnected mid-tile, the survivor received a replacement attempt after 0.859 s, and SQLite recorded one committed row across two attempts. The returning worker committed 34 tiles across five jobs. The run used disposable SQLite data. See `dist/rc-0.2.1rc2/worker-recovery-55d81576.json`.
- Physical iPhone background/lock, physical WebGPU and cross-network relay checks remain open on RC2. The current candidate has not been published.

After RC2, keyed requests from the current SDKs and CLI use
`POST /api/v1/jobs/idempotent`. Older coordinators reject that route, so the
current clients cannot silently create an ordinary job if they are pointed at
an older build. The RC2 wheel remains useful for rehearsing this compatibility
boundary. The dedicated route is pending packaging.

### Release candidate `0.2.1rc3`

- Verified the existing wheel at SHA-256 `442B4BF41686BBA6A7FC8451DDF8B4832503CEEA418F177F4D338DA8854CDEA6`. A clean offline install outside the checkout passed dependency checks, startup, and browser asset smoke checks.
- The installed CLI submitted a scoped, keyed job twice and received the same job ID. `swarm watch` showed the waiting job and its verified completion, and `swarm result` downloaded bytes matching the independent reference. The loopback CPU run used disposable SQLite data. See `dist/rc-0.2.1rc3/terminal-pilot.json`.
- Source suites passed 138 Python and 50 JavaScript tests. The trusted WebSocket TLS case was skipped on Windows because the loopback certificate was substituted. Physical device and cross-network acceptance remain open.

### Release candidate `0.2.1rc4`

- Wheel SHA-256 `95546142327095482B4754DE03FEB825D987D224EEDF7002CF4971978DDA193E`. A clean offline install outside the checkout passed dependency, startup, and browser asset checks.
- The installed terminal rehearsal checked readiness before and after a Node worker joined, verified one persisted job across a keyed retry, watched completion, and downloaded a matching reference result. A mismatched checksum was rejected and preserved the existing file. See `dist/rc-0.2.1rc4/terminal-pilot.json`.
- Source tests passed 144 Python and 50 JavaScript cases. The trusted WebSocket TLS case was skipped on Windows. Windows reported a loopback connection-reset warning during the installed rehearsal, which exited successfully. Physical and cross-network checks remain open.

## 7. Security, data and capacity controls

- [ ] **Keep the host interface private.** Restrict the dashboard control endpoints and integration API to the intended local access model. Verify the relay exposes only its public worker, asset, health, and rendezvous routes. Set explicit network access rules for any future hosted API.
- [x] **Scope access to the job as well as the action.** Scoped API tokens now use immutable `tok:{token_id}` principals (fixing duplicate-name aliasing and 59–80 char submit failures) and ownership is enforced across `/api/v1/jobs`, status, SSE (with live revocation/expiry re-checks), result download, pause, resume, and cancel; `host` retains full visibility and non-host active views omit worker/relay metadata. Verified in `tests/engine/test_hardening_regressions.py`. (Still open for future hosted multi-tenant releases: explicit project/account hierarchy.)
- [ ] **Review credential lifecycle.** Test host versus contributor authorization, scoped key expiry and revocation, QR rotation, one-use relay invites, token rotation, and behavior of already-open streams after revocation. Keep live secrets and invite links out of shared reports and logs.
- [ ] **Add and document admission limits.** Bound requests before expensive processing where possible. Cover upload size, decoded input size, frame and batch sizes, socket and stream counts, worker slots, queue depth, job work and time, retry budgets, and stored bytes. External users need a clear response when a limit is reached.
- [ ] **Check the trust boundary in every deployment.** Confirm origin and connection policies, minimum required access to SQLite and backups, and relay route separation. Review the public configuration and dependency changes before enabling access.
- [ ] **Define what data can leave the host.** The current relay operator can read forwarded task and result payloads. A worker receives its assigned input. For the first relay beta, use trusted operators and contributors with non-sensitive test data. If confidential workloads enter scope, review the transport, worker access, retention, and customer guarantees before admitting them.
- [x] **Put retention into operation.** Terminal jobs (`completed`, `failed`, `cancelled`) receive `expires_at` (`SWARM_RESULT_TTL_SECONDS`, default `86400`; `0` disables expiry). Every `60 s`, the maintenance loop runs `JobStore.prune_expired_data()` off the event loop, deleting expired `job_results`, `tiles`, and `reports` rows, clearing `jobs.input_json`, stamping `jobs.pruned_at`, and evicting matching entries from `completed_results` and terminal `engine._jobs`. Compact `jobs` metadata remains visible (`data_pruned: true`, `report: null`); `/result` returns `404`. Active (`running`) and `queued` jobs are double-guarded by SQL status checks and survive cleanup and restart with committed tiles, retry counts, inputs, deadlines, and verification state intact. Documented in [integration API](integration-api.md#retention-and-expiry) and verified by `tests/engine/test_sqlite_retention.py`.
  - **Per-table growth measurement** (disposable DB: 1× `64×64` MC + 3× `256×256` MC + 1× `256×256×4` RGBA convolution, `1,880,064` bytes, `459` pages): `tiles.result` `663,552` B (`35.3%`), `job_results.data` `663,552` B (`35.3%`), `jobs.input_json` `349,711` B (`18.6%`), `reports.snapshot` `3,416` B (`0.2%`).
  - **4-cycle submit → complete → expire → prune reuse test** (4 jobs/cycle, 16 jobs total, no `VACUUM`): Cycle 1 fill `2,125,824` B (`519` pages, `85` free) → prune `500` free pages (`jobs=4, pruned=4, inputs=0, tiles=0, results=0, reports=0`). Cycle 2 fill reused freed pages with `0` B growth (`2,125,824` B, `519` pages, `85` free). Cycles 3–4 grew by `2` pages (`+8,192` B total) for retained compact `jobs` metadata (`2,134,016` B, `521` pages, `wal=0` throughout). Physical file size did **not** shrink automatically (no `VACUUM` on the request/maintenance path; offline `VACUUM` is needed to reclaim file high-water mark).
  - **Remaining limits:** `jobs` metadata rows and `audit_events` still grow slowly without a metadata-purge cap; `SWARM_MAX_QUEUE_DEPTH` does not bound total retained disk bytes across concurrent non-expired jobs.
  - **Independent checkout review:** four disposable cycles of four `256 × 256` Monte Carlo jobs kept the file at 1,167,360 bytes. Each prune left 266 reusable pages, no retained tiles, results or reports, and four more compact job rows. The WAL was 0 bytes after each prune. This was a storage test with deterministic fixture data. The review also kept cache eviction on the coordinator event loop, preserved a previously saved result's expiry across restart, and checked the old preview endpoint after expiry.
- [ ] **Define contributor controls and disclosure.** Explain CPU/GPU use and what work is received before consent. Confirm Stop/Disconnect halts new work immediately, and that the host respects device visibility, browser capabilities, and contributor limits.

**Pass criteria.** Permissions, isolation, restart behavior, and capacity limits
are covered by defensive application tests. A second reviewer signs off on the
deployment configuration and policy for the release audience. See the
[threat model](security-threat-model.md).

## 8. Host and contributor experience

- [ ] Make the shortest path usable for a first-time host. Start the host, open the dashboard, generate the correct QR from the Wi-Fi address, and submit or receive a supported job.
  - The checkout adds `swarm check` to check SQLite persistence and compatible worker readiness before the first terminal job. The first-time operator trial remains open.
- [ ] Verify the iPhone flow from camera scan to explicit Join, automatic calibration, Connected/Idle, active contribution, and Disconnect. Explain expected Safari behavior when the page is backgrounded or the phone locks.
- [ ] Distinguish physical devices from logical workers, capability from backend actually used, and completed work from estimated progress. Render queue, waiting for workers, retries, pause, cancellation, recovered progress, and checksum status in clear language.
- [ ] Cover common setup failures. Include a blocked Wi-Fi pairing path, expired QR, missing WebGPU, full worker pool, lost internet connection, and unavailable relay. Give the user the next action from the relevant screen.
- [ ] Verify usable layouts and controls on laptop and iPhone screen sizes, with keyboard navigation, visible focus, readable contrast, and clear status updates. Preserve the approved SWARM design while testing actual data.
- [ ] Publish short launch, pairing, integration, and troubleshooting guides. Include tested browsers, limits, support contact, and safe instructions for sharing the diagnostic report.

**Pass criteria.** A first-time tester installs, pairs, completes a job, and
interprets the result using the docs. A contributor can join and stop without
learning worker counts, tiles, or scheduler modes.

## 9. Internet relay and operations

- [x] **Close the relay packaging gap.** `deploy/relay/Dockerfile` and `deploy/relay/Dockerfile.dockerignore` now include `convolution.mjs` and `webgpu.mjs`. `scripts/check_relay.py` enforces `.dockerignore` parity and recursively verifies static ES module imports from `worker.mjs` and `calibration.mjs`, backed by `tests/engine/test_relay_server.py`. (Still open: real Docker container smoke test and HTTPS/WSS staging.)
- [ ] **Verify an isolated relay container.** Confirm the image builds, health checks pass, the process uses its limited runtime permissions, and coordinator administrative routes stay private. Record the exact image version and the supported relay capacity.
- [ ] **Stage HTTPS/WSS with approval.** Set up a dedicated test hostname, a valid certificate, the required WebSocket upgrades and idle timeouts, restricted access, and secrets stored outside the repository. Keep the coordinator and SQLite on the host. Use staging credentials and non-sensitive workloads.
- [ ] **Exercise the remote lifecycle.** Verify unused-link expiry, one-use invitation behavior, connectivity after a Wi-Fi-to-mobile-data change, coordinator tunnel interruption, mid-job disconnect/reassignment, invitation revocation, and recovery after a relay restart. Record what must be rejoined after a restart.
- [ ] **Measure relay limits.** Check many normal idle invites and the expected active connection envelope in staging. Use the measured safe capacity for an invite cap and document the single-process behavior before offering broader availability.

**RC7 relay preflight on Windows.** The standalone staged-package check passed browser assets, coordinator route isolation, and two-way WebSocket traffic. The focused relay suites passed 14 tests. The trusted WSS case was skipped after Windows substituted the loopback certificate. Compose configuration validated with temporary values. Docker Desktop exited during startup, so the container build and runtime smoke remain pending on a working Docker host. Public staging and mobile-data verification remain pending approval.
- [ ] **Monitor the first deployments.** Track uptime and readiness, queue depth and oldest job age, active workers, retries, checksum failures, WebSocket disconnects, database size, and backup success. Connect an alert channel to an owner and rehearse one alert and response.
- [ ] **Practise backup and restore.** Create a consistent SQLite backup, restore it to a separate location, and confirm queued jobs, a completed result, and access rules. Record the tolerated data loss and recovery time based on the rehearsal.
- [ ] **Write a rollback procedure.** Keep the previous wheel and relay image, a compatible backup, and a tested way to pause new invitations and submissions while protecting outstanding jobs. Decide who can roll back and verify health and reference output afterward.

**Pass criteria.** The installed candidate works with the staged relay on a
real second network. The operator can detect a fault, explain the effect on
workers, and restore service using the runbook. See the
[relay deployment guide](../deploy/relay/README.md).

## 10. Release-candidate test session

Run the hands-on checks after development on the frozen candidate. Use the
**Lenovo laptop with the RTX 3050** and the **iPhone XR**. Switch the same
iPhone from Wi-Fi to mobile data for the internet checks. Use an isolated
coordinator, a disposable database for restart and failure cases, and staging
credentials. Record browser versions and the exact build for each session.

| Order | Scenario | Pass criteria |
| --- | --- | --- |
| 1 | Clean host install and fresh startup | The installed host opens the console, serves its bundled browser assets, accepts the expected configuration, and reports ready |
| 2 | Trusted-LAN pairing and consent | iPhone Safari opens the QR link, work starts only after Join, the console shows the right number of devices and workers, and Disconnect stops new assignments |
| 3 | Independent workload reference | The application downloads a known Mandelbrot or Monte Carlo result and its digest matches the independent reference |
| 4 | Consecutive compatible jobs | The laptop and iPhone join once, idle between jobs, contribute again on the next job, and both results remain retrievable |
| 5 | Matched CPU, GPU, and mixed benchmarks | Same input and scheduler across laptop CPU-only, laptop WebGPU-only, laptop CPU plus WebGPU, and laptop CPU plus WebGPU plus iPhone CPU. Run a warm-up and at least five measured trials per setup. Every result matches |
| 6 | Real input workload | If shipping convolution with WebGPU, submit a fixed synthetic input and verify the downloaded GPU result byte-for-byte with the CPU reference. If shipping CPU support alone, verify its documented CPU behavior |
| 7 | Worker loss and rejoin | Disconnect the iPhone after it has an active assignment. Unfinished work is reassigned within the measured recovery budget. The final result matches and progress counts each tile once |
| 8 | Coordinator restart with a queue | The same active job resumes from durable progress, queued jobs follow the expected order, and completed outputs remain accessible after restart |
| 9 | Mobile lifecycle | Background Safari and return. The host reports the contribution state accurately, and any rejoin path observes consent and resource limits |
| 10 | Public relay staging, Wi-Fi off on the phone | A private invite opens on mobile data, WSS works with the expected hostname, a verified job completes, and the dashboard records the remote contribution |
| 11 | Remote revocation and outage | A revoked contribution stops. A relay outage has a clear state and a fresh invite or reconnect restores service as documented. The host remains private |
| 12 | Support and rollback rehearsal | A second person follows the setup instructions, reports an issue, and restores the previous working version from the documented artifacts and backup |

The current benchmark runner covers CPU-only, GPU-only, and the three-worker
mixed setup. Add or run the laptop CPU-plus-WebGPU setup separately for the
comparison that isolates adding the iPhone. Use the same laptop power mode,
network conditions, input, and persistence settings. Alternate setup order
where practical, keep the raw data, and include every exclusion with its reason.
Report median and range. Use downloaded outputs for correctness evidence.

For every release case record the version and commit, date, test environment,
input and backend settings, expected outcome, actual outcome, evidence link,
tester, and reviewer. For a benchmark also record job IDs, elapsed times,
per-worker contribution and timing, and output digest. Remove live tokens,
private invitations, personal data, and customer payloads from shared evidence.

### LAN acceptance session on `0.2.1rc1` (20–21 December 2026)

- **Artifact:** `dist/rc-0.2.1rc1-20261220-2248/swarm_platform-0.2.1rc1-py3-none-any.whl`
  (verified SHA-256 `50203977DC9E2C3618A9FF9A98E0C8D61FF7557FFB27FFE631FC02276219E1F3`,
  installed in `%TEMP%\swarm-rc-venv-20261220-2248`, run from `%TEMP%\swarm-rc-work-20261220-2248`
  with disposable SQLite DB `dist/lan-acceptance-0.2.1rc1-20261220-2321/acceptance.sqlite3`
  on port `8011`, `SWARM_MAX_WORKERS=4`).
- **Devices:** Lenovo laptop (`AMD Ryzen 7 7435HS`, `RTX 3050` WebGPU browser tab + laptop CPU browser tab) and physical **iPhone XR** (Safari over LAN Wi-Fi).
- **Evidence directory (gitignored, tokens omitted):** `dist/lan-acceptance-0.2.1rc1-20261220-2321/`.

| Check | Result | Verified details |
| --- | --- | --- |
| Step 1 — Clean startup & pairing | **PASS** (note below) | Installed `0.2.1rc1` started outside checkout with disposable DB, served LAN pairing QR (`pairing-qr-fresh.svg`, `pairing-qr-step4.svg`), and iPhone XR joined with explicit Join tap in Safari. Initial QR expired during a 30-min pause and was rotated once. |
| Step 2 — Calibration & 2 consecutive API jobs | **PASS** | iPhone XR (`d303d7a1…`, `remote-1`, `cpu`, `protocol_caps: ["v2"]`) auto-allocated 1 worker with no manual worker selection. Two consecutive `256 × 256` (`1024` samples) Monte Carlo jobs submitted via scoped API token (`jobs:read`, `jobs:write`, `resources:read`, revoked afterward): `a76225ea…` (`5.625 s`, 16/16 tiles) and `97a77b27…` (`5.875 s`, 16/16 tiles). Both reused the exact same worker ID without rejoining, returned SHA-256 `536bab12c9aea79a8f1b16f920027235b065a81e77d7638f9f7a5338c072b058`, and served `X-Verification-Status: reference_matched`. Report: `step2-consecutive-iphone.json`. |
| Step 3 — Mid-job Disconnect & recovery | **PASS** | `1024 × 1024` (`4096` samples) job `3e724ff37c384e1b9abeeaab7f62b1ff` (`45.734 s`). iPhone XR disconnected at `70/256` committed tiles after `22` commits / `23` dispatches; status moved to `disconnected` with `kernels: []` and zero post-disconnect assignments. SQLite confirmed interrupted tile `3e724ff37c384e1b9abeeaab7f62b1ff:256:256` had `attempts: 2`, `result_bytes: 8192`; `256/256` tiles committed (`22` iPhone + `234` local Node CPU `69cdbb03…`). Output SHA-256 matched reference `efa9e74876b026dfe5a5268217f19925e3b592e55f73426394c94173f87f15d0` (`reference_matched`). Report: `step3-disconnect-recovery-v2.json`. (First attempt `8ee7a35b…`, `step3-disconnect-recovery.json`, finished in `44.797 s` before the Disconnect tap: 101 iPhone / 155 local CPU tiles, matching SHA-256.) |
| Step 4 — Matched CPU / WebGPU / Mixed benchmark | **PASS** (`n=3`/mode, caveats below) | Workload: `monte-carlo.v1`, `512 × 512`, `1024` samples (64 tiles), `adaptive` scheduling. Warm-up separated from 3 measured trials per mode. All 12 runs (3 warm-ups + 9 measured: 1+3 `cpu-only`, 1+3 `webgpu-only`, 1+3 `mixed`) matched reference SHA-256 `c709e64588e997b10d0c96e35e2fb33c03c505f9b74e80051bb70e7ad48ab9cf` with `X-Verification-Status: reference_matched`, zero GPU fallback (`fallback_observed: false`), and **all 3 measured `mixed` trials committed work from all three resources** (`host:cpu`, `host:webgpu`, `remote-1:cpu`). Reports: `step4-gpu-and-mixed.json`, `step4-cpu-only.json`, `step4-summary.json`. |

Step 4 measured results (`512 × 512`, `1024` samples, `n=3` measured trials per mode, separate warm-ups excluded):

| Mode | Coordinator elapsed median (min–max) | Submit-to-download median (min–max) | Speedup vs CPU (coord / e2e) | Per-resource commits (measured trials) | Fallback |
| --- | --- | --- | --- | --- | --- |
| Laptop CPU-only (`host:cpu`) | **6.922 s** (`6.735–8.672 s`) | **7.094 s** (`6.921–8.844 s`) | 1.00× / 1.00× | `host:cpu`: 64, 64, 64 | No |
| Laptop WebGPU-only (`host:webgpu`) | **5.078 s** (`3.484–5.531 s`) | **5.266 s** (`3.672–5.734 s`) | 1.36× / 1.35× | `host:webgpu`: 64, 64, 64 | No |
| Mixed (`host:cpu` + `host:webgpu` + `remote-1:cpu`) | **5.203 s** (`3.140–6.125 s`) | **5.391 s** (`3.328–6.297 s`) | 1.33× / 1.32× | T1 (`3.140 s`): 17 / 31 / 16 · T2 (`5.203 s`): 19 / 30 / 15 · T3 (`6.125 s`): 21 / 32 / 11 | No |

Per-mode trial ordering & telemetry observations:
- `webgpu-only` and `mixed` ran in rotated order (`webgpu-only`, `mixed`, `mixed`, `webgpu-only`, `webgpu-only`, `mixed`) after one warm-up each with all three browser workers connected. `cpu-only` ran immediately afterward with only `host:cpu` connected (`connected_workers: 1`, `declared_backends: ["cpu"]`).
- At `512 × 512` (64 tiles), total reported WebGPU compute was only **`130–355 ms`** (`host:cpu` alone: `2,074–2,774 ms`), while coordinator `result_processing_ms` ranged **`547–4,198 ms`** across trials (`webgpu-only`: `1,487–2,832 ms`; `cpu-only`: `1,759–4,198 ms`; `mixed` WebGPU dispatch gaps `between_assignments_ms`: `843–3,875 ms`). On this small grid, end-to-end latency was dominated by coordinator result-processing/SQLite commit jitter rather than GPU compute, explaining the `3.14–6.13 s` spread and why `mixed` median (`5.203 s`) slightly trailed `webgpu-only` (`5.078 s`) while achieving the fastest individual trial (`3.140 s`).

Recorded limitations / blockers from this session:
- **Automated screenshots blocked:** Chrome DevTools remote debugging was unavailable (`DevToolsActivePort` ENOENT), so host-console screenshots were not captured automatically. Pairing QR SVGs were served directly from `dist/lan-acceptance-0.2.1rc1-20261220-2321/` (`pairing-qr*.svg`).
- **iPhone Safari `capabilities: {}`:** On auto-join, iPhone XR Safari reported empty `capabilities` (likely omitted Web API fields or calibration timeout), yet auto-allocated 1 CPU worker, advertised `protocol_caps: ["v2"]`, and profiled cleanly after real tiles (`compute_ms_per_tile: 73.7 ms`, `pixels_per_sec: 21,893`).
- **Remaining Section 10 items:** physical convolution WebGPU, coordinator restart during a live browser session, and public HTTPS/WSS relay over mobile data. The RC2 Safari background and lock evidence is recorded below. Repeat that lifecycle check on the wheel selected for the pilot.

### Four-mode `1024 × 1024` benchmark on `0.2.1rc1` (21 December 2026)

- **Artifact:** `dist/rc-0.2.1rc1-20261220-2248/swarm_platform-0.2.1rc1-py3-none-any.whl`
  (verified SHA-256 `50203977DC9E2C3618A9FF9A98E0C8D61FF7557FFB27FFE631FC02276219E1F3`,
  isolated venv `%TEMP%\swarm-rc-venv-20261220-2248`, run from `%TEMP%\swarm-rc-work-20261220-2248`,
  disposable SQLite DB `dist/bench-1024-0.2.1rc1-20261221-0017/bench-1024.sqlite3`, port `8015`, `SWARM_MAX_WORKERS=4`).
- **Workload:** `monte-carlo.v1`, **`1024 × 1024`**, **`4096` samples** (256 tiles), **`adaptive`** scheduler, reference SHA-256 `efa9e74876b026dfe5a5268217f19925e3b592e55f73426394c94173f87f15d0`.
- **Design & evidence (gitignored, zero live tokens):** `dist/bench-1024-0.2.1rc1-20261221-0017/` (`trials.jsonl`, `run_order.json`, `summary.json`, `run_mode.py`). 4 excluded warm-ups (1/mode, retained in `trials.jsonl` with `excluded_reason: "warmup"`) + 20 measured trials (5/mode) interleaved and rotated in serpentine order across Rounds 1–5 (`M2/M4` → `M3` → `M1` → `M1` → `M3` → `M2/M4` → `M4/M2` → `M3` → `M1` → `M1` → `M3` → `M2/M4` → `M4/M2` → `M3` → `M1`). All **24/24 runs** completed with matching reference digest, **`X-Verification-Status: reference_matched`**, zero GPU fallback, and every intended resource committing work in every mixed trial. Initial join code expired before Round 4 `M3` and was rotated once via `POST /benchmark/session`.

| Mode (`n=5` measured) | Coord median (min–max) | E2E median (min–max) | Speedup vs `M1` (coord / e2e) | Median committed tiles (min–max) | Fallback |
| --- | --- | --- | --- | --- | --- |
| `M1` Laptop CPU-only | **77.391 s** (`65.281–78.563 s`) | **78.125 s** (`66.218–79.266 s`) | 1.00× / 1.00× | `host:cpu`: 256 (`256–256`) | No |
| `M2` Laptop WebGPU-only | **18.719 s** (`13.594–19.031 s`) | **19.516 s** (`14.078–21.312 s`) | **4.13× / 4.00×** | `host:webgpu`: 256 (`256–256`) | No |
| `M3` Laptop CPU + WebGPU | **20.578 s** (`17.203–24.766 s`) | **21.844 s** (`17.609–25.375 s`) | 3.76× / 3.58× | `host:webgpu`: 203 (`201–205`), `host:cpu`: 53 (`51–55`) | No |
| `M4` Laptop CPU + WebGPU + iPhone XR CPU | **20.219 s** (`15.406–23.828 s`) | **20.812 s** (`15.843–24.484 s`) | 3.83× / 3.75× | `host:webgpu`: 171 (`161–180`), `host:cpu`: 47 (`45–52`), `remote-1:cpu`: 38 (`30–43`) | No |

- **Direct `M3` vs `M4` (what the iPhone XR adds):**
  - Coordinator elapsed: `20.578 s` → `20.219 s` (**`-0.359 s`**, **`1.018×`**).
  - Submit-to-download: `21.844 s` → `20.812 s` (**`-1.032 s`**, **`1.050×`**).
  - The iPhone XR contributed **`38` median tiles (`30-43`)** in every `M4` trial. `M4` finished faster than `M3` in three of five rounds, and the end-to-end ranges overlapped. The measured rounds alternated an order (`M4`, `M2`, `M3`, `M1`) and its reverse. The difference in medians is specific to this run.
- **Coordinator overhead telemetry & SQLite limitation:**
  - In `M2` (`webgpu-only`), reported RTX 3050 compute across 256 tiles was **`1.446 s` median** (`1.341-1.787 s`). `result_processing_ms` was **`8.186 s` median** (`5.482-9.886 s`) and `between_assignments_ms` was **`6.620 s` median** (`5.174-7.955 s`). These counters suggest result processing and assignment cadence are priorities for profiling. Their medians are not a breakdown of wall-clock time.
  - The `host:webgpu` median `non_compute_in_flight_ms` was **`0.801 s`** in `M2`, **`2.197 s`** in `M3`, and **`4.035 s`** in `M4`. Its median `between_assignments_ms` was **`9.128 s`** in `M3` and **`8.138 s`** in `M4`. Profile these differences before changing WebGPU batching or CPU eligibility.
  - **Telemetry limitation:** `0.2.1rc1` exposes combined `result_processing_ms` (validation, SQLite writes, spot checks, and broadcast work) and `between_assignments_ms`, **not** isolated SQLite write/commit latency. (Resolved in `0.2.1rc2`, which reports `sqlite_tile_write_ms` separately — see below.)

### iPhone XR Safari background & lock lifecycle on `0.2.1rc2` (21 December 2026)

- **Artifact:** `dist/rc-0.2.1rc2/swarm_platform-0.2.1rc2-py3-none-any.whl`
  (verified SHA-256 `31450DA2FC6CE8ADE4CAC894ADBC9FB4488924E810A8C100392108F485BB4596`,
  isolated venv `%TEMP%\swarm-rc2-verify-a60bc3d4`, port `8016`, disposable SQLite DB
  `dist/safari-lifecycle-0.2.1rc2-20261221-1236/safari-lifecycle.sqlite3`).
- **Setup:** 1 laptop CPU backup worker (`host`) + physical **iPhone XR** (Safari over Wi-Fi `192.168.1.34`, Automatic allocation: 1 physical participant, 2 logical CPU workers; reported `processors: 4`, `webgpu_adapter: "unsupported"`, `calibration_cells_per_s: 682667`).
- **Workload:** `monte-carlo.v1`, `1024 × 1024`, `4096` samples (256 tiles), `adaptive` scheduler, reference SHA-256 `efa9e74876b026dfe5a5268217f19925e3b592e55f73426394c94173f87f15d0`.
- **Evidence (gitignored, zero live tokens):** `dist/safari-lifecycle-0.2.1rc2-20261221-1236/` (`run1-attempt1-finished-fast.json`, `run1-safari-background-attempt2.json`, `run2-safari-lock.json`, `summary.json`).

| Case | Job ID | Elapsed | Disconnect observed | Phone tiles / dispatches | Retried tiles | Duplicate rows | Digest / header | Safari return behavior |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Run 1 attempt 1 *(preserved)* | `2d4bf3fb…` | `26.578 s` | Both workers `disconnected` right after completion | `124` (`64`+`60`) | `0` | `0` | `efa9e74876…` / `reference_matched` | Asked to **Join** again |
| Run 1 attempt 2 *(background)* | `13071ca0…` | `26.406 s` | `t=9.922 s` (`129/256` tiles), 0 post-disconnect dispatches | `54` / `56` | **`2`** (`:64:512`, `:960:448`, `attempts: 2`) | `0` | `efa9e74876…` / `reference_matched` | Required **Join** again (new `participant_id` & `worker_id`s) |
| Run 2 *(phone lock)* | `919499fd…` | `25.328 s` | `t=12.2 s` (`156/256` tiles), 0 post-disconnect dispatches | `64` / `64` | `0` *(both in-flight tiles committed at `t=11.8 s`)* | `0` | `efa9e74876…` / `reference_matched` | Showed **disconnected** on unlock; did not auto-resume |

- **New `0.2.1rc2` timing breakdown observed:** Run 1 attempt 2 recorded isolated `sqlite_tile_write_ms: 1,572.5 ms` across `202` laptop-worker tiles (`~7.8 ms/tile`), `protocol_decode_ms: 333.4 ms`, `result_validation_ms: 118.1 ms`, and `spot_check_ms: 0.0 ms`.
- **Behavior observed on RC2:** Both backgrounding Safari and locking the iPhone XR disconnected its workers during a job. The timeline shows no new phone assignments after the first recorded disconnect in either case. The backup worker finished both jobs, and returning to Safari required another **Join**. The sampled timeline does not establish the exact delay from the phone action to disconnect.
- **Independent review:** verified the RC2 wheel digest, SQLite integrity, all three stored output digests against the reference, and 256 unique committed rows per run. Exactly two tiles required a second attempt in the background run. The lock run had no retries.
  - **Independent review:** verified the exact wheel hash, SQLite integrity, all 24 stored output digests against the independent reference, and 256 committed tiles per run. Recalculated the end-to-end statistics from the raw trials and checked that each intended device and backend committed work.

### LAN pilot smoke test on `0.2.1rc4` (21 December 2026)

- **Artifact:** `dist/rc-0.2.1rc4/swarm_platform-0.2.1rc4-py3-none-any.whl`
  (verified SHA-256 `95546142327095482B4754DE03FEB825D987D224EEDF7002CF4971978DDA193E`,
  isolated venv `%TEMP%\swarm-rc4-verify-fbd1d27f`, port `8017`, disposable SQLite DB
  `dist/lan-smoke-0.2.1rc4-20261221-1251/rc4-smoke.sqlite3`).
- **Evidence (gitignored, zero live tokens):** `dist/lan-smoke-0.2.1rc4-20261221-1251/` (`job1-verified.json`, `job2-lock.json`, `summary.json`).
- **Job 1 (`c9dd4f61…`, `256 × 256`, `1024` samples, `verify=spot_check`) — PASS with defect found:**
  - Output matched reference SHA-256 `536bab12c9aea79a8f1b16f920027235b065a81e77d7638f9f7a5338c072b058` (`X-Verification-Status: reference_matched`, `spot_checked_tiles: 5`). iPhone XR contributed `6` tiles (`4` + `2`), laptop backup `10` tiles.
  - **Defect discovered (fix before wider pilot):** synchronous `spot_check` verification blocked the coordinator's asyncio event loop for **`35,849 ms`** out of **`38,125 ms` total** (**94.0%** of job duration, `~6.9–7.4 s/tile × 5 tiles`, while total compute across all 3 workers was `909 ms`), causing `SwarmClient.wait()` to hit its `15 s` HTTP timeout on `GET /api/v1/jobs/{id}`. Move `spot_check` off the event loop before recommending `--verify spot_check` to first-time pilot users.
- **Job 2 (`b519a6d3…`, `1024 × 1024`, `4096` samples, `verify=none`, phone lock) — PASS:**
  - Both iPhone workers dropped immediately to `disconnected` at `t=24.7 s` (`158/256` tiles, `82` phone commits / `84` dispatches, zero post-disconnect assignments).
  - Both unfinished tiles (`:832:576`, `:896:576`, `attempts: 2`) were reassigned to the laptop backup worker with `duplicate_tile_rows: 0`. Completed in **`39.860 s`**, SHA-256 `efa9e74876b026dfe5a5268217f19925e3b592e55f73426394c94173f87f15d0` (`reference_matched`).
  - **Safari return screen verified via user screenshot:** showed status pill **`Offline`**, clear message **`"Sharing stopped when the page was hidden. Tap Join SWARM to reconnect."`**, `Connected: 0`, `Tiles: 88` (`6 + 82`), and `Grid cells: 3,60,448` (`88 × 4,096` — exact match).
- **Step 2 (first-time user pilot):** still pending an external human tester running the wheel and [docs/lan-pilot-quickstart.md](lan-pilot-quickstart.md) independently. Recommend offloading `spot_check` off the event loop first (or instructing testers to pass `--verify none` until fixed).

**Spot-check responsiveness fix after RC4.** RC4's physical job results were
confirmed from SQLite. The checkout now runs reference computation on a
background thread and checks that the original attempt is still valid before
recording a result. A one-worker CPU loopback run used the same 256 × 256
Monte Carlo workload at 1,024 samples. The output matched the reference,
three tiles passed spot checks, and all 82 concurrent status requests returned
within 0.204 seconds. See `dist/spot-check-responsiveness-source.json`. Package
the fix and repeat the acceptance check on the wheel selected for the pilot.

### Release candidate `0.2.1rc5` — GIL-free `spot_check` verification (21 December 2026)

- **Artifact:** `dist/rc-0.2.1rc5/swarm_platform-0.2.1rc5-py3-none-any.whl`
  (verified SHA-256 `CC582E0B739C1C166FADEEFB02958A4B3C5652181686BF19B344E5B327CAFC12`,
  Python `0.2.1rc5`, JS `0.2.1-rc.5`).
- **Root cause & fix:** Running pure-Python `verify_tile` inside `asyncio.to_thread()` still contended on the Python GIL during Monte Carlo spot checks. Added persistent subprocess worker `apps/coordinator/engine/verify_worker.py` + `verify_tile_isolated()` in `apps/coordinator/engine/verification.py` (with `_DEFAULT_VERIFY_TILE` compatibility check in `apps/coordinator/engine/service.py` so tests monkeypatching `engine_service.verify_tile` continue passing), and inlined `_xorshift32` in `reference_monte_carlo_tile()`.
- **Automated tests:**
  - JavaScript: `npm test` → **`50 passed, 0 failed, 0 skipped`**.
  - Python: full `pytest` run → `148 passed`, `3 failed` (the 3 `test_queue_transitions.py` cases monkeypatching `engine_service.verify_tile`); after preserving monkeypatch compatibility, focused `pytest` → **`6 passed, 0 failed`** (`3` `test_queue_transitions.py` spot-check cases + `3` new `test_spot_check_isolated.py` cases).
  - Installed smoke check: `scripts/check_installed_swarm.py` in fresh `%TEMP%\swarm-rc5-verify` → **passed**.
- **Live `0.2.1rc5` `--verify spot_check` responsiveness verification** (`dist/rc5-verify-20261221/rc5-spot-check-evidence.json`, job `d070dfec724f4021a6df55f9106003d4`, `256 × 256`, `1024` samples, `5` spot-checked tiles, laptop Node CPU worker, `5 s` HTTP timeout):
  - `status_polls`: **`205`**, **`status_poll_median_ms`: `3.94 ms`**, **`status_poll_max_ms`: `26.26 ms`** (down from **`>15,000 ms` timeout** on `0.2.1rc4`).
  - `healthz_max_ms`: **`25.37 ms`**, **`timeouts`: `0`**.
  - `elapsed_seconds`: **`42.672 s`** (`spot_check_ms_total`: `41,689.8 ms` — completely off the coordinator GIL/event loop).
  - Output SHA-256: `536bab12c9aea79a8f1b16f920027235b065a81e77d7638f9f7a5338c072b058` (**`reference_matched`**).
- **Step 2 (first-time user pilot):** ready to hand `dist/rc-0.2.1rc5/swarm_platform-0.2.1rc5-py3-none-any.whl` and [docs/lan-pilot-quickstart.md](lan-pilot-quickstart.md) to an external tester.
  - Independent review matched the packaged verifier to the checkout, checked SQLite integrity, and confirmed the stored reference output and 16 unique commits, including five spot checks. The poll timings are from the saved run summary. The observed wall-clock completion time remains about 43 seconds.
  - Full Python suite after the final verifier change: 150 passed, one skipped. The trusted WebSocket TLS test was skipped because Windows substituted the loopback certificate.
  - RC5 reads the verifier reply while holding a shared lock. Keep this wheel for the first-time LAN pilot and package the source fixes below in a new candidate before widening the pilot.

### Post-RC5 source changes - verifier recovery

- `SWARM_VERIFIER_TIMEOUT_S` defaults to 30 seconds per exchange with the verifier subprocess, including the request write and response read. Checks share one subprocess and wait their turn before that timeout starts.
- A hung, crashed, or malformed verifier is discarded. A still-current tile is retried within the job's retry budget. The coordinator logs the outage for the affected tile and does not penalize the contributor.
- Regression coverage exercises a stalled response, a blocked pipe write, process exit and restart, invalid responses, and a successful retry with one durable tile commit and unchanged contributor reliability. These are source-checkout results. The existing RC5 wheel does not include these changes.
- Full source regression on Windows: 156 Python tests passed, one trusted WebSocket TLS case skipped due to loopback certificate substitution, and 50 JavaScript tests passed.

### Release candidate `0.2.1rc6` - installed verifier recovery (21 December 2026)

- Wheel: `dist/rc-0.2.1rc6/swarm_platform-0.2.1rc6-py3-none-any.whl`, SHA-256 `9B40989A29A45A0A223E22E194AAC034EA12EE7C9910CB6078C955C69461B512`. Built from a temporary source copy with Python 3.12.10 and cached setuptools 84.2.1. The fresh verification environment used the dependencies from the RC5 verification environment and passed `uv pip check`.
- Installed smoke passed on an ephemeral loopback port and temporary SQLite database. The wheel served health, readiness, host, contributor, and runtime assets. All 50 JavaScript tests also passed after the version bump.
- Installed loopback recovery passed. A deliberately hung verifier with a 0.5-second test timeout was reaped and the worker received a stale acknowledgment at 0.547 seconds. The replacement verifier accepted the second attempt, leaving exactly one SQLite tile row, full worker reliability, and one outage event. The downloaded Monte Carlo result matched the reference. Raw evidence: `dist/rc-0.2.1rc6/verifier-recovery.json`.
- Installed pilot rehearsal passed with one Node CPU contributor over loopback. Two consecutive jobs used the same worker, both matched their reference digests, the optional queue cancellation preserved the earlier downloadable result, and the pilot token was revoked. The Windows server logged connection-reset errors around progress-stream closure during the rehearsal. All workflow assertions passed. Raw evidence: `dist/rc-0.2.1rc6/pilot-loopback.json`.
- First-time LAN pilot remains pending. Use the [LAN pilot quickstart](lan-pilot-quickstart.md) for Windows setup, QR pairing, and the consecutive-job workflow.
- Follow-up source fix: the Python SDK consumes the end of the chunked HTTP response before returning a terminal progress snapshot. Repeating the two-job workflow and queue cancellation with the updated source client against the installed RC6 coordinator produced no Windows progress-stream connection resets. This fix is outside the frozen RC6 wheel.

### Release candidate `0.2.1rc7` - Windows progress streams (21 December 2026)

- Wheel: `dist/rc-0.2.1rc7/swarm_platform-0.2.1rc7-py3-none-any.whl`, SHA-256 `18AB94ED52EA8241FB03EA045E8573758283B33A427ABE422891E23E55CFB79C`. The isolated install reused the verified RC6 dependency set and passed `uv pip check` and the installed coordinator smoke check.
- Windows installed rehearsal passed with one Node CPU worker across two consecutive reference-matched jobs. Queue cancellation, retrieval of the earlier result, and token revocation passed. The Windows progress-stream resets seen in RC6 did not recur. All 50 JavaScript tests passed. Raw evidence: `dist/rc-0.2.1rc7/pilot-loopback.json`.
- RC7 is the candidate for the first-time Windows and phone [LAN pilot](lan-pilot-quickstart.md). Physical onboarding remains pending.

### v1.0 LAN release audit (21 December 2026)

- **Artifact audited (unchanged, no rebuild needed):** `dist/rc-0.2.1rc7/swarm_platform-0.2.1rc7-py3-none-any.whl`
  (`144,897` B, SHA-256 `18AB94ED52EA8241FB03EA045E8573758283B33A427ABE422891E23E55CFB79C`);
  pilot bundle `dist/rc-0.2.1rc7/SWARM-0.2.1rc7-LAN-Pilot.zip`
  (`148,691` B, SHA-256 `75D1CAB234017B31A68A4A1D13E63311B93D38BCD5D43400FF2D16737615905F`).
- **Release-critical software audit:** zero remaining release-critical code defects found for v1.0 LAN scope. Fixed stale doc wording in [lan-pilot-quickstart.md](lan-pilot-quickstart.md) (`0.2.1rc1`/`RC3–RC4` references updated to `0.2.1rc7`, added verified RC4 Safari return message).
- **Automated verification (passed):**
  - Python: `pytest -q -rs` → **`158 passed, 0 failed, 0 skipped, 1 warning`** (`96.55 s`).
  - JavaScript: `npm test` → **`50 passed, 0 failed, 0 skipped`** (`2.64 s`).
  - Installed wheel evidence (`dist/rc-0.2.1rc7/pilot-loopback.json`): two consecutive `reference_matched` jobs on the same Node CPU session (`4e39d25d…`), queued-job cancellation preserving active job, older result refetch intact, pilot token revoked, zero Windows progress-stream resets.
- **Physical testing (PASSED on RC7 — 21 December 2026):** see [rc7-final-acceptance-summary.json](../dist/rc-0.2.1rc7/rc7-final-acceptance-summary.json) and [v1-lan-acceptance-test.md](v1-lan-acceptance-test.md).
  - **Artifact:** `swarm_platform-0.2.1rc7-py3-none-any.whl` (`144,897` B, SHA-256 `18AB94ED52EA8241FB03EA045E8573758283B33A427ABE422891E23E55CFB79C`) installed into clean `C:\swarm-v1-test\.venv`, SQLite `acceptance.sqlite3` (`PRAGMA integrity_check: ok`), port `8011`, Wi-Fi `192.168.1.34`.
  - **Step 1 & 2 (install, pairing, `check`):** iPhone XR Safari paired over Wi-Fi with automatic allocation (`2` logical CPU workers, `693,169` calibration cells/s, WebGPU unavailable). `swarm check` exited `0` (`Coordinator: ok`, `Persistence: healthy`, `2 ready for Monte Carlo`).
  - **Windows AV finding:** Avast flagged the unsigned `pip`-generated `swarm-host.exe` stub with heuristic false positive `IDP.Generic`. Documented safe workaround in both quickstart and acceptance docs: launch via signed `python.exe -m benchmarks.launch` and `python.exe -m packages.swarm_cli` (do not disable antivirus).
  - **Step 3 (consecutive verified jobs + cancel):** `same_contributor_session: true`. `job-1` (`3e1ff027…`, `256×256`, `10` spot checks, `0` failures, `85.25 s`, `reference_matched`, zero timeouts); `job-2` (`1654ad62…`, `256×256`, `1` spot check, `0` failures, `10.0 s`, `reference_matched`); active `de380f08…` (`3.125 s`, `reference_matched`) completed while queued `5a4f2a7c…` cancelled cleanly; older result `3e1ff027…` refetched identically.
  - **Step 4 (heterogeneous `1024 × 1024` & phone-lock recovery):**
    - Connected 3-resource run `a9e4c573…`: **`7.562 s`** (`reference_matched`, `256/256` tiles, `0` dup) — RTX 3050 `host:webgpu` `206` tiles *(adaptive batches 1–3: `{"1":56,"2":66,"3":6}`)*, `host:cpu` `21`, iPhone XR `remote-1:cpu` `29` (`15+14`).
    - Phone-lock run `b96a6596…`: **`7.140 s`** (`reference_matched`, `efa9e74876…`, `256/256` tiles, `0` dup, CLI `result --expect-sha256` exit `0`) — RTX 3050 `host:webgpu` `215` tiles *(batches 1–3: `{"1":78,"2":64,"3":3}`)*, `host:cpu` `24`, iPhone XR `remote-1:cpu` `17` (`8/8`, `9/9`, both transitioned cleanly to `disconnected` with `0` post-disconnect assignments).
  - **Step 5 (shutdown):** test token revoked, contributors disconnected, host stopped cleanly. **SWARM v1.0 LAN physical acceptance PASSED — ready to close v1.0 and plan v2.0 Internet Computing.**

## 11. Pilot, launch and follow-up

- [ ] **Run a small pilot.** Start with a named group and an agreed capacity. Give them an installed build, a short onboarding guide, a sample job, a support contact, and a way to report install, network, or correctness problems.
- [ ] **Set exit criteria before the pilot starts.** Define the required completed workflows and stability for the pilot. Track setup completion, job completion, wait time, repeated dropouts, verification outcomes, and support feedback. Fix blockers and rerun the affected acceptance checks on the new candidate.
- [ ] **Complete public release materials.** Publish release notes, supported platforms, measured limits, known limitations, install/upgrade/rollback instructions, privacy information, and support ownership. Decide project licensing and third-party notices with the team before distribution.
- [ ] **Keep paid and hosted commitments explicit.** If the first release includes payment or hosted accounts, complete customer isolation, quotas, usage records, onboarding, access removal, and the relevant support and data policies before accepting customers. These items can follow an invite-only, self-hosted LAN release.
- [ ] **Take the release decision against evidence.** Confirm correctness, resource bounds, rollback, and the required gates for the promised network mode. Block release for corrupted results, lost accepted jobs, unauthorized access to jobs or data, missing contributor stop controls, or a failed restore.
- [ ] **Roll out in stages.** Distribute the verified artifacts to the agreed audience first. Check install feedback and health before expanding invitations. Confirm successful verified jobs after each change. Pause expansion and use the runbook when the agreed thresholds are breached.
- [ ] **Review the first release window.** Review failures, support issues, resource use, and unexpected costs. Update the known limits and prioritize fixes based on real use before increasing capacity or adding workload types.

### Proposed ownership

| Owner | First deliverable | Review partner |
| --- | --- | --- |
| Joshua, engine and integration | Queue restart recovery and the sustained-load acceptance report | Alfred for persistence and Aakash for worker execution |
| Alfred, networking and persistence | Relay package and staging runbook, SQLite backup and restore evidence | Joshua |
| Nirmal, frontend and user experience | Host and contributor onboarding, device states, and the tester guide | Aakash |
| Aakash, runtime and kernels | Browser capability and fallback behavior, deterministic CPU/GPU output checks | Joshua |

### Start here

1. Add a repeatable sustained queue run through the installed API,
   WebSockets, and SQLite with output verification.
2. Complete clean-install CI and fix the relay's missing worker imports.
3. Set the first release's support limits, data rules, and job permissions.
4. Freeze the candidate, run the laptop/iPhone acceptance session, and
   release to the pilot audience when the appropriate gate passes.
