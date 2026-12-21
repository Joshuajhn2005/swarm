# SWARM Developer Integration API v1

Start the coordinator (`.\scripts\start_swarm.ps1`) and connect browser or local workers once. Authorized local applications (or integrations authenticated with scoped API tokens) can discover available resources, query supported kernels, submit queued workloads with priorities, stream progress, and retrieve verified outputs.

## Authentication & Rate Limiting

- **Host token** (`X-Host-Token`): full local control (automatically printed at startup).
- **Scoped API tokens** (`X-Host-Token`, `X-API-Key`, or `Authorization: Bearer <token>`): issued via `POST /api/v1/tokens` with explicit scopes (`jobs:read`, `jobs:write`, `resources:read`) and per-minute rate limits (`429 Too Many Requests` with `Retry-After`).
- All `/api/v1/*` routes enforce local loopback access (`127.0.0.1` / `::1`) unless fronted by an explicit HTTPS reverse proxy. The relay never exposes `/api/v1/*` or `/benchmark/*`.

## Endpoints

| Method & Path | Scope | Description |
| --- | --- | --- |
| `GET /healthz` | Public | Minimal health probe (`status`, `version`, `uptime_seconds`) |
| `GET /readyz` | Public | Readiness probe verifying SQLite database health |
| `GET /api/v1/health` | `resources:read` | Coordinator health, queue depth, active job, connected workers |
| `GET /api/v1/resources` | `resources:read` | Connected physical participants, logical workers, real browser capabilities, reliability scores, and measured per-backend performance profiles |
| `GET /api/v1/kernels` | `resources:read` | Allowlisted kernel catalog (`mandelbrot.v1`, `monte-carlo.v1`, `convolution.v1`) with parameter bounds and presets |
| `POST /api/v1/jobs` | `jobs:write` | Submit a job immediately or into the persistent priority queue (`priority` 0–100, `verify`: `none` or `spot_check`) |
| `POST /api/v1/jobs/idempotent` | `jobs:write` | Submit or replay an SQLite-backed job using a required `Idempotency-Key` |
| `GET /api/v1/jobs` | `jobs:read` | List queued, running, and completed jobs |
| `GET /api/v1/jobs/{id}` | `jobs:read` | Live snapshot, queue position, or archived completion report |
| `GET /api/v1/jobs/{id}/result` | `jobs:read` | Download completed output bytes (`uint16-le` for fractal/Monte Carlo, `uint8` for convolution) with `X-SHA256` and `X-Verification-Status` headers |
| `GET /api/v1/jobs/{id}/events` | `jobs:read` | Server-Sent Events (SSE) stream of live job progress until terminal state |
| `POST /api/v1/jobs/{id}/cancel` | `jobs:write` | Cancel active or queued job |
| `POST /api/v1/jobs/{id}/pause` | `jobs:write` | Pause active job |
| `POST /api/v1/jobs/{id}/resume` | `jobs:write` | Resume paused job |
| `POST /api/v1/tokens` | Host token | Create a scoped API token |
| `GET /api/v1/tokens` | Host token | List API token metadata (hashes and secrets omitted) |
| `DELETE /api/v1/tokens/{id}` | Host token | Revoke an API token |
| `GET /api/v1/diagnostics` | Host token | Privacy-preserving diagnostic snapshot |

## Deadlines, pause, restart, and worker loss

- **Admission (`409`)**: `POST /api/v1/jobs` still returns HTTP `409` when no connected worker is compatible with the requested kernel and backend policy. Once accepted, jobs run sequentially in priority order (`0`–`100`, FIFO within equal priority).
- **Explicit deadlines**: `deadline_ms` (1,000–86,400,000 ms) begins only when a job becomes active (`activated_at`); time spent waiting in the queue is excluded. Live enforcement uses monotonic time. `activated_at` and `deadline_at` (UTC ISO timestamps) are persisted in SQLite on activation and exposed on job snapshots.
- **Pause and resume**: pausing drains in-flight tiles without dispatching new work. A job's explicit deadline continues counting down while paused. Pausing clears any active worker-loss grace timer; resuming with no compatible worker connected starts a fresh full 60-second grace period (unless the explicit deadline expires sooner).
- **Worker-loss grace period**: if an active, unpaused job loses every compatible worker (including a `webgpu`-required job left with CPU-only workers, or when remaining workers report `unsupported` or are quarantined), it waits up to **60 seconds** (`worker_loss_grace_seconds` in `/benchmark/status` and `/api/v1/jobs/{active_id}`) while incompatible workers remain idle. Reconnecting a compatible worker within the grace window clears the timer and resumes the same job with new attempt IDs for unfinished tiles. If the grace expires, the job fails with `"no compatible WebGPU workers available within grace period"` (for `backend_policy: "webgpu"`) or `"no compatible workers available within grace period"`, and the next queued job is promoted automatically.
- **Background enforcement and terminal transitions.** The coordinator checks leases, deadlines, retry limits, and worker-loss grace periods throughout its lifespan. Each terminal transition (`completed`, `failed`, `cancelled`) is finalized once. A stale result matching the issued assignment is acknowledged as stale so the contributor can request work again on the same connection. Only committed tiles count toward progress. With SQLite, an older failed or cancelled job remains queryable by status and events after restart even when it has no completion report. Its result endpoint returns HTTP `409`.
- **Cancellation.** Cancelling a queued job removes it from the queue. Cancelling the active job promotes the next queued job and keeps the worker sockets connected, including when a contributor returns a result from the cancelled job. When the queue is empty, worker sockets close with code `1000` (`Job cancelled`).
- **Coordinator restart & schema migration**: with `SWARM_DB` configured, the coordinator resumes an active job from its committed tiles and restores queued jobs in priority order, preserving retry counts, verification mode, and successful spot-check counts. Unfinished assignments receive new attempt IDs. Queued jobs without `activated_at` keep their full `deadline_ms` until promoted. Active jobs with persisted `deadline_at` retain their remaining budget (`deadline_at` minus current UTC time), enforced with monotonic time after restart, and fail immediately with `"job deadline exceeded"` if already past due. Databases created before `activated_at` and `deadline_at` existed are auto-migrated with nullable columns; already-`running` or claimed legacy rows conservatively anchor their deadline to `created_at + deadline_ms`. Pause state is reset on restart, and contributors reconnect with a fresh 60-second worker-loss grace period.

## Python SDK (`swarm` / `packages.swarm_client`)

```python
import os
from swarm import SwarmClient

client = SwarmClient(os.environ["SWARM_TOKEN"])
print(client.resources()["healthy_workers"])

job = client.submit(
    "monte-carlo.v1",
    size=256,
    iterations=1024,
    backend="auto",
    priority=80,
    verify="spot_check",
)
snapshot = job.wait()
if snapshot["job"]["status"] == "completed":
    grid_bytes = job.result()
    print(snapshot["report"]["verification_status"], len(grid_bytes))
```

### Recover a progress stream after a disconnect

The Python and JavaScript SDKs' `job.events()` and `client.events(job_id)` reopen the event
stream up to three times by default when transport fails, the stream closes
early, or the server returns `502`, `503`, or `504`. Set `reconnect_attempts=0`
in Python or `{reconnectAttempts: 0}` in JavaScript to disable reconnects. The new stream starts at the job's current state, so
intermediate updates during the outage can be missed. The SDK suppresses an
unchanged first snapshot and never resubmits the job. Authorization failures
surface immediately. If the reconnect budget runs out before a terminal
snapshot arrives, Python raises `SwarmError` and JavaScript throws an `Error`.

The coordinator sends a keepalive comment after five seconds without a progress
update. A completed job whose data expired can still provide a terminal snapshot.

### Recover a submission after a lost response

On a coordinator that supports keyed submission with `SWARM_DB` configured,
pass `Idempotency-Key` to `POST /api/v1/jobs/idempotent` or `idempotency_key` to
the Python SDK. The JavaScript SDK accepts `idempotencyKey` and `swarm submit`
accepts `--idempotency-key`. Generate and save a new key for
each intended job before sending it. Use 1–128 ASCII letters, digits, dots,
underscores, or hyphens.

```python
job = client.submit(
    "monte-carlo.v1", size=256, iterations=1024, idempotency_key=saved_request_id,
)
```

- First acceptance returns `201`. After an uncertain response, send the same
  settings and key using the same credential principal. A replay returns `200`,
  `Idempotency-Replayed: true`, and the original job ID. Poll its status normally.
- Reusing the key with different settings returns `409`. Skipping the key
  keeps the original one-request-per-job behavior. The SDK never retries automatically.
- A successful key is saved atomically with the job. A failed admission does
  not reserve it. Replays work after restart, even without a compatible worker
  or if the queue is full. Authorization and rate limits still apply.
- The key remains usable while the compact job record exists, including after
  retention removes its output. An expired output still returns `404`. A keyed
  request without SQLite returns `409`.
- The dedicated route is available in the checkout after `0.2.1rc2`. Older
  coordinators reject it. Current SDK clients propagate that error without
  falling back to ordinary submission. RC2 clients that use the header on
  `POST /api/v1/jobs` still work with current coordinators and share the same keys.

### 2D Image Convolution (`convolution.v1`)

```python
from swarm import SwarmClient

client = SwarmClient("YOUR_TOKEN")
gray = bytes([128] * (128 * 128))
job = client.submit_convolution(128, 128, gray, channels=1, preset="gaussian_5x5", verify="spot_check")
done = job.wait()
filtered_bytes = job.result()
```

## JavaScript / TypeScript SDK (`packages/swarm-sdk/index.mjs`)

```js
import { SwarmClient } from './packages/swarm-sdk/index.mjs';

const client = new SwarmClient(process.env.SWARM_TOKEN);
const job = await client.submit('monte-carlo.v1', { size: 128, iterations: 256 });
for await (const progress of job.events()) {
    console.log(progress.status, progress.committed_tasks);
    if (progress.status === 'failed' || progress.status === 'cancelled') {
        throw new Error(`SWARM job ${progress.status}`);
    }
}
const bytes = await job.result();
```

## Developer CLI (`packages.swarm_cli`)

```powershell
.\.venv\Scripts\python.exe -m packages.swarm_cli health
.\.venv\Scripts\python.exe -m packages.swarm_cli resources
.\.venv\Scripts\python.exe -m packages.swarm_cli kernels
.\.venv\Scripts\python.exe -m packages.swarm_cli submit monte-carlo.v1 --size 256 --iterations 1024 --wait --output grid.bin
```

### Filter an exported frame

With a compatible contributor already joined, an editor or script can export
a frame and call the CLI without using the dashboard. Use a scoped `SWARM_TOKEN`
with `jobs:write` and `jobs:read`. The command below runs from the current
checkout. The `0.2.1rc2` wheel also provides it as `swarm filter-frame`.

```powershell
python -m packages.swarm_cli filter-frame .\frame-001.ppm .\filtered-001.ppm `
  --preset sharpen_3x3 --backend auto --idempotency-key edit-42-frame-001
```

The command reads binary 8-bit PPM (RGB) or PGM (grayscale) with max value 255
and sides up to 2,048 pixels, sends the frame to the existing convolution
kernel, and saves the filtered frame in the same format. It prints the job ID,
output path, and recorded verification status. The command uses spot checks.
An editor still handles frame extraction, timeline operations, audio, and
encoding outside SWARM.

Create the output directory first. With SQLite enabled, keep one idempotency
key per frame and reuse it only for the same input and settings. A retry accepts
a byte-identical existing output. A different existing output causes an error.
If an interrupted process leaves a partial file, choose a new output path and
retry with the original key. An unsupported preset or malformed frame is
rejected, and a missing compatible contributor produces HTTP `409`.

## Worker result timings

Host job snapshots and archived reports in the current checkout break down
`workers[].timing` for fully committed dispatches whose results match the tasks sent:

| Field | What it measures |
| --- | --- |
| `protocol_decode_ms` | Frame decoding, protocol checks and result normalization |
| `result_validation_ms` | Tile result length, value range and reported compute time checks |
| `spot_check_ms` | Host reference computation and comparison, with `spot_check_samples` counting verified tiles |
| `sqlite_tile_write_ms` | Opening the SQLite connection, issuing tile and status updates, committing, and closing the connection. `sqlite_tile_write_samples` counts persisted tiles. |

The stage counters are parts of `result_processing_ms`. The SQLite counter
excludes packing the tile bytes, lease writes and final output or report storage.
In the checkout after RC4, reference spot checks run on a background thread.
`spot_check_ms` includes the wait for that thread. A result whose attempt expires
or is superseded during verification is treated as stale. The coordinator still
owns task state, job completion, and SQLite writes.
The running coordinator reuses one SQLite connection on its event-loop thread
for tile claims and tile writes. Each claim or write retains its own transaction.
Background retention, reads and other database operations use separate connections.
An in-memory run reports zero SQLite samples. Existing `between_assignments_ms`
continues to measure the gap from the previous acknowledgment to the next
assignment. Worker totals can overlap in wall-clock time. Older reports may
lack the new fields.

For a controlled loopback comparison, run the same worker and scheduler against
in-memory and disposable SQLite coordinators. This command alternates run order,
excludes a warm-up per arm, and verifies each downloaded result against the
independent reference. Use a fresh report path and a free loopback port.
The report records primary database and WAL file sizes separately.

```powershell
python -m benchmarks.loopback_scheduler --compare-storage --kernel monte-carlo.v1 `
  --size 256 --iterations 1024 --workers 1 --repeat 5 --port 8104 `
  --output .\dist\storage-profile.json
```

## Retention and expiry

Terminal jobs (`completed`, `failed`, `cancelled`) are stamped with `expires_at` using `SWARM_RESULT_TTL_SECONDS` (default `86400`; `0` disables automatic expiry). Every `60 s`, the coordinator maintenance loop runs `JobStore.prune_expired_data()` off the asyncio event loop:

- **Deleted on expiry:** `job_results` binary output rows, `tiles` rows (including duplicated tile BLOBs), `reports` snapshots, and `jobs.input_json` (stored source payloads for `convolution.v1`). Matching entries are also evicted from the coordinator's in-memory `completed_results` cache and terminal `engine._jobs` map.
- **Preserved after expiry:** compact `jobs` metadata rows (`job_id`, `kernel`, `width`, `height`, `status`, `error`, `owner`, `priority`, `verification_status`, `spot_checked_tiles`, `created_at`, `activated_at`, `deadline_at`, `expires_at`, `pruned_at`). `GET /api/v1/jobs` and `GET /api/v1/jobs/{job_id}` continue returning this metadata with `data_pruned: true` (`report: null`), while `GET /api/v1/jobs/{job_id}/result` returns `404`.
- **Never pruned:** `running` and `queued` jobs (double-guarded by SQL status checks) keep all inputs, committed tiles, retry counts, deadlines, and verification state across cleanup and restart recovery.
- **Compaction:** pruning does **not** run `VACUUM` in the request or maintenance path; SQLite places freed pages on the freelist and reuses them for subsequent jobs. Physical file shrinkage requires an offline maintenance `VACUUM`.
