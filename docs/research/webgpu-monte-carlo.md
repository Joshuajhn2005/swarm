# Experimental WebGPU Monte Carlo backend

## Implementation

The existing deterministic `monte-carlo.v1` contract is unchanged. Each tile
uses its global cell index to seed the same xorshift32 stream. When a browser
worker can create a WebGPU adapter, device and compute pipeline, it dispatches
the WGSL kernel. The GPU writes 32-bit hit counts into a storage buffer; the
runtime checks the range and returns the existing 16-bit result format. The
GPU device and pipeline are reused by that logical worker.

The shader preserves the CPU predicate `a*a + b*b < 2^32`. Since `a` and `b`
are 16-bit unsigned values, each square fits in a 32-bit word. The shader
compares `a*a <= 0xffffffff - b*b`, which is equivalent without overflowing
the sum. A missing adapter, initialization error or compute/readback error
falls back to `monteCarloTile` on CPU. Mandelbrot continues to use CPU workers.

The contributor must press **Join SWARM** before capability probing. The page
reports adapter availability without reading the adapter vendor or model.
The coordinator uses the preferred backend to retain CPU and WebGPU slots
when adaptive scheduling reduces concurrency. It records reported backend
counts for committed tiles. These reports are self-declared.

WebGPU is restricted to secure contexts and availability varies by browser.
The browser worker APIs are documented at [MDN: GPU](https://developer.mozilla.org/en-US/docs/Web/API/GPU) and [MDN: WorkerNavigator.gpu](https://developer.mozilla.org/en-US/docs/Web/API/WorkerNavigator/gpu).

## Verification status

| Check | Status |
| --- | --- |
| Deterministic CPU reference and registered checksum | Passed before this backend |
| API and adapter capability-report privacy | Automated unit-tested |
| CPU fallback when WebGPU is absent | Automated worker-runtime tested |
| WGSL compilation on a browser GPU | Passed on December 15, 2026 |
| GPU output equality with the CPU reference | Registered digest and offset tile both matched |
| Real WebGPU execution on the RTX 3050 | Passed in Brave using D3D12, driver 591.66 |
| End-to-end GPU timing including device setup, transfer and readback | Pending |
| iPhone XR CPU participation alongside laptop CPU and WebGPU | Physically verified across five measured runs |

Do not report GPU speedup from the implementation alone. The 64 x 64,
64-sample registered reference digest remains
`25e54141dc89906c82c1c004b8bbebd31029836104410001b657d6f284be809b`.
Compare that output digest after a real GPU run. Measure initialization and
readback overhead as part of end-to-end time. Keep the previous CPU results as
a separate baseline.

The December 15 run reported 293.70 ms for the first tile and 4.60 ms for
the offset tile, both on WebGPU. The tiles differ and the first timing
includes initialization. Reported VRAM was 4094 MiB. Device-wide monitoring
reached 42% utilization and temperature stayed at 46°C. The monitoring
cannot isolate SWARM activity. A controlled speed comparison remains pending.

### Mixed laptop run

SQLite report `bd59e842` records a 256 × 256 Monte Carlo job at 1024 samples
per cell using single scheduling. The laptop's WebGPU slot committed 9
tiles and its CPU slot committed 7. All 16 tiles finished in 1.093 seconds.
The archived grid digest matched the independent reference
`536bab12c9aea79a8f1b16f920027235b065a81e77d7638f9f7a5338c072b058`.
The phone disconnected before dispatch in this run. This verifies mixed CPU
and WebGPU execution on the laptop.

### Mixed laptop and phone run

SQLite report `f230910e0197477c8d5d7c9576f3c428` records the same 256 × 256
Monte Carlo workload at 1024 samples per cell with single scheduling. All
16 tiles completed in 0.985 seconds and the archived digest matched the
independent reference. The laptop committed 4 WebGPU and 4 CPU tiles. The
connected phone committed 8 CPU tiles across two slots. This confirms
contributions from all three resources in one job. The controlled mixed
benchmark specifies one phone slot and repeated trials, so this run is
physical correctness evidence.

## Run the browser correctness check

From the project directory, start the local static app:

```powershell
.\.venv\Scripts\python.exe -m uvicorn apps.coordinator.main:app --host 127.0.0.1 --port 8012
```

Open [the verification page](http://127.0.0.1:8012/runtime/webgpu-check.html)
in the desktop browser and select **Run verification**. The page uses the
same dedicated worker as SWARM. It checks the registered digest for a
64 × 64 tile and compares every cell of an offset, non-square tile at
4096 samples with CPU output. Both tiles must report WebGPU and match
their references for a WebGPU pass. The timings are diagnostic per-tile
measurements. A controlled speed comparison needs repeated same-workload
runs and adapter identification.

### Required WebGPU run

SQLite report `9a0fbfaa` records a 256 × 256 Monte Carlo job at 1024
samples per cell with the Require WebGPU policy. All 16 tiles were
committed by one laptop WebGPU slot in 1.641 seconds. The coordinator
reported a matching reference checksum. This verifies GPU-only allocation
on the laptop. The recorded time is one trial.

### Sustained GPU recovery

Brave ran a 1024 × 1024 Monte Carlo job at 4096 samples per cell with
Require WebGPU. The uninterrupted run `663c74dd` completed all 256
tiles in 9.266 seconds. In run `7c3ff958`, the only GPU worker disconnected
after 8 committed tiles. The host displayed **Waiting for a WebGPU worker**
and retained all 8 tiles. The laptop then rejoined with a new worker ID
and completed 248 tiles. All 256 tiles reported WebGPU and the run took
17.609 seconds including the interruption.

Both grids matched the independently computed CPU digest
`efa9e74876b026dfe5a5268217f19925e3b592e55f73426394c94173f87f15d0`.
SQLite recorded one attempt per tile in the physical run. The separate
automated WebSocket case disconnects a worker holding four assigned tiles,
observes new attempt IDs on a replacement, and checks that the CPU slot
stays idle and the result matches the reference. The automated test uses
CPU reference computation with simulated backend declarations.

### Matched laptop CPU and GPU comparison

Brave ran a 512 × 512 grid at 1024 samples per cell with single-tile
scheduling. Both policies used the same connected laptop worker and
local SQLite coordinator. One warm-up per mode was excluded. Measured
pairs ran in CPU/GPU, GPU/CPU, then CPU/GPU order.

| Backend policy | Measured seconds | Median | Range | Archived jobs |
| --- | --- | ---: | --- | --- |
| CPU only | 7.610, 6.844, 6.969 | 6.969 s | 6.844–7.610 s | `10660a59`, `5ae3523f`, `7d916656` |
| Require WebGPU | 3.422, 3.031, 3.765 | 3.422 s | 3.031–3.765 s | `7cff3e5e`, `a248f5ff`, `96d2e419` |

All six archived digests matched the separately computed CPU reference
`c709e64588e997b10d0c96e35e2fb33c03c505f9b74e80051bb70e7ad48ab9cf`.
All 64 tiles in each job committed on their first attempt and reported
the requested backend. The WebGPU median was 2.04× faster for this
workload and configuration. These are coordinator elapsed times. The
runs do not separate compute, transfer, and queue delay.

### Mixed laptop and iPhone XR series

The host console ran the same 512 x 512 grid at 1024 samples per cell with
single-tile scheduling and Automatic execution. The laptop joined with two
Brave workers, one preferring WebGPU and one using CPU. Safari on the iPhone
XR joined with one CPU worker over Wi-Fi. Each job required all three workers.

| Run | Job | Elapsed | Laptop CPU tiles | Laptop WebGPU tiles | iPhone CPU tiles |
| --- | --- | ---: | ---: | ---: | ---: |
| Warm-up | `ae40eb69` | 2.406 s | 17 | 32 | 15 |
| 1 | `d790c839` | 2.265 s | 16 | 31 | 17 |
| 2 | `f61b9108` | 2.844 s | 16 | 30 | 18 |
| 3 | `d229462a` | 2.547 s | 14 | 30 | 20 |
| 4 | `e5283927` | 2.328 s | 17 | 31 | 16 |
| 5 | `4d6947c5` | 2.750 s | 16 | 31 | 17 |

All six jobs committed 64 tiles and the console reported a matching reference
checksum for each. Laptop CPU counts are derived from the console's CPU total
less the iPhone CPU count. The final job also showed all three counts separately
in Device Network. The five measured jobs had a median of 2.547 s and a range
of 2.265–2.844 s. The earlier CPU-only and GPU-only series used the same
workload in a separate session. The comparison does not isolate the effect of
adding the phone from adding the second laptop worker or other session effects.
The host-console run captured job elapsed time and contributions. Worker timing
breakdowns and an independent hash of the downloaded grids were not collected here.

## Compare three resource setups

Restart the coordinator after the protocol update and refresh contributor
tabs. Use the same laptop power mode, Wi-Fi and database settings throughout.
Choose the following in **Advanced contribution settings**, then join.

| Series | Laptop | iPhone XR |
| --- | --- | --- |
| CPU | One worker, CPU only | Disconnected |
| GPU | One worker, Prefer WebGPU | Disconnected |
| Mixed | Two workers, Prefer WebGPU | One worker, CPU only |

The first laptop slot prefers WebGPU for Monte Carlo. The second uses CPU.
Start each series from the project root after the requested workers connect.

```powershell
.\.venv\Scripts\python.exe -m benchmarks.backend_comparison cpu cpu-runs.json
.\.venv\Scripts\python.exe -m benchmarks.backend_comparison gpu gpu-runs.json
.\.venv\Scripts\python.exe -m benchmarks.backend_comparison mixed mixed-runs.json
```

Each series runs a warm-up and five measured jobs using the same 256 × 256
Monte Carlo grid, 1024 samples per cell and single scheduling. It checks
the downloaded grid digest, worker membership and committed backends, and
writes the median, range and raw reports. A GPU fallback or absent contribution
invalidates the corresponding setup. Repeat an invalid series with a new
report name and keep the invalid report as evidence.

Use `--size 512` on all three commands to use the grid from the matched
laptop comparison above. Use the same grid size across configurations.
The runner also saves per-run worker timing totals when the coordinator
exposes timing data.

## Worker timing

Live job status and archived completion reports include `workers[].timing`
for workers with a measured dispatch. A dispatch counts once after all its
tiles commit. A rejected, partial, or abandoned dispatch contributes no
timing sample, and older reports may have no timing fields.
The coordinator uses a high-resolution clock for these intervals so short
dispatches remain measurable on Windows.

| Field | Measurement |
| --- | --- |
| `in_flight_ms` | From the coordinator sending an assignment to receipt of the complete result frame |
| `result_processing_ms` | Frame receipt through decoding, validation and result commit, including persistence when enabled |
| `reported_compute_ms` | Sum of worker-reported execution time for plausible samples |
| `non_compute_in_flight_ms` | Remaining in-flight time for those same samples, including transport, serialization and runtime handoffs |
| `between_assignments_ms` | From the coordinator sending the previous acknowledgment to dispatching the next assignment to the same worker on the same job |

`completed_dispatches`, `compute_samples` and `between_assignments_samples`
give the denominators for the respective totals. Compute time comes from
the worker and may include initialization, GPU dispatch and readback. The
remaining in-flight time combines several costs and cannot isolate network
latency. Totals across workers can exceed job wall time because workers
run concurrently. Continue to compare end-to-end job times for speedup.

### Windows loopback check

Two warmed Node CPU workers processed a 256 x 256 Monte Carlo grid at
1024 samples per cell over WebSockets on the laptop, using an in-memory
coordinator. Each scheduling mode ran three times in rotated order.
All nine grids matched the independent reference digest.

| Scheduling | Elapsed seconds | Median | Range |
| --- | --- | ---: | --- |
| Single | 0.422, 0.391, 0.391 | 0.391 s | 0.391–0.422 s |
| Fixed | 0.391, 0.391, 0.359 | 0.391 s | 0.359–0.391 s |
| Adaptive | 0.343, 0.375, 0.375 | 0.375 s | 0.343–0.375 s |

A separate telemetry check verified the same digest and recorded a
plausible compute sample for every successful dispatch in each mode.
In that check, fixed batching used 4 dispatches versus 16 with single
scheduling. It recorded 31 ms between assignments across both workers
versus 71 ms for single scheduling. Both jobs took approximately 0.406 s
end to end in that check.

These are short CPU loopback runs. Browser, SQLite, LAN, and GPU timing
breakdowns still need to be measured with this instrumentation.
