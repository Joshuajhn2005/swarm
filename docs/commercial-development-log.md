# SWARM Commercial Development Log

Session date: 2026-12-15 / 2026-12-16  
Working directory: `D:\SWARM\SWARM-Foundation`

## 1. Repository Audit & P0 Stabilization

- **Baseline observed before edits**: `80 passed, 2 skipped` in Python (`pytest -q`), `41 passed` in JavaScript (`npm test`).
- **Root cause of skipped Windows TLS tests**: `tests/engine/test_lan_probe.py` checked `shutil.which("pwsh")` and `shutil.which("openssl")`. Neither `pwsh` nor `openssl` was on the default Windows `PATH`, even though Git for Windows provided `C:\Program Files\Git\usr\bin\openssl.exe` (`OpenSSL 3.5.7`).
- **Resolution**: Added a Windows fallback in `relay_origin` (`tests/engine/test_lan_probe.py`) to locate Git's `openssl.exe`. Both `test_untrusted_relay_rejected[untrusted]` and `test_relay_round_trip[trusted]` now execute and pass on Windows without certificate substitution.
- **Relay smoke script fix (`scripts/check_relay.py`)**: Fixed `PermissionError: [WinError 32]` on Windows during `TemporaryDirectory` cleanup by ensuring `process.wait()` / `kill()` and bounded directory removal retry after closing stdout.

## 2. P1 — Commercial Developer Platform & Multi-Job Orchestration

- **Persistent Multi-Job Priority Queue (`apps/coordinator/engine/service.py`, `apps/coordinator/engine/job_store.py`)**:
  - Added `allow_queue`, `priority` (`0..100`), `owner`, `deadline_ms`, `queue_position`, `restore_all()`, and `promote_next_job()` while keeping `EngineService.create_job()` backwards-compatible when `allow_queue=False`.
  - Extended SQLite schema (`jobs` migrations + WAL mode + `job_results` table + `api_tokens` table + `audit_events` table) so completed binary results and queued jobs survive across consecutive submissions and restarts.
- **Versioned Developer API (`/api/v1/*` in `benchmarks/lan_probe.py`)**:
  - Implemented `/healthz`, `/readyz`, `/api/v1/health`, `/api/v1/resources`, `/api/v1/kernels`, `GET/POST /api/v1/jobs`, `GET /api/v1/jobs/{id}`, `GET /api/v1/jobs/{id}/result`, `GET /api/v1/jobs/{id}/events` (SSE), `POST /api/v1/jobs/{id}/cancel|pause|resume`, `POST/GET/DELETE /api/v1/tokens`, and `GET /api/v1/diagnostics`.
- **SDKs & CLI**:
  - Upgraded `packages/swarm_client.py` (`SwarmClient`, `SwarmJob`, `AsyncSwarmClient`, `submit_convolution`) and added `swarm/__init__.py` (`from swarm import SwarmClient`).
  - Added developer CLI `packages/swarm_cli.py`.
  - Added JavaScript/TypeScript SDK `packages/swarm-sdk/index.mjs` and `packages/swarm-sdk/index.d.ts`.

## 3. P2 — Resource Intelligence & Heterogeneous Scheduler

- **Resource Intelligence (`apps/coordinator/engine/resources.py`)**:
  - Tracks physical participants (`participant_id`), logical workers (`worker_id`), per-participant worker budgets, browser-reported capabilities (`processors`, `memory_gb`, `connection`, `webgpu_adapter`, `calibration_cells_per_s` — never fabricated metrics), worker reliability scores, quarantine state, and per-`(worker_id, kernel, backend)` EMA performance profiles.
  - Cost-aware backend selection (`select_backend`) automatically falls back to CPU under `auto` policy if CPU is measured faster than WebGPU (with 1.15× hysteresis).
- **Heterogeneous Scheduler (`apps/coordinator/engine/scheduler.py`, wrapped by `benchmarks/batch_scheduler.py`)**:
  - Added reliability-weighted primary slot selection, reliability-bounded batch limits, and straggler detection with single-attempt speculative backup execution (`claim_speculative_backup` in `EngineService`) where first valid commit wins.

## 4. P3 — Real-World Computational Workload (`convolution.v1`)

- Implemented deterministic tiled 2D integer image convolution (`convolution.v1`) for grayscale (`channels=1`) and RGBA (`channels=4`, preserving alpha) across:
  - Python reference (`apps/coordinator/engine/verification.py`)
  - JS CPU kernel (`packages/compute-kernels/convolution.mjs`)
  - WebGPU WGSL compute shader (`packages/compute-kernels/webgpu.mjs`, `createConvolutionGpu`)
  - Browser worker runtime (`packages/worker-runtime/worker.mjs`, `benchmarks/lan_worker.html`)
  - Local Node benchmark worker (`benchmarks/local_worker.mjs`)
  - Strict protocol v2 schema (`packages/protocol/worker-message-v2.schema.json`)
- Supported presets: `box_blur_3x3`, `gaussian_5x5`, `sharpen_3x3`, `edge_laplacian_3x3`, `emboss_3x3`, `sobel_x_3x3`, `sobel_y_3x3`, plus custom 3×3 or 5×5 integer kernels with divisor and bias.
- Verified bit-for-bit parity between Python reference and Node.js CPU implementation for both grayscale and RGBA tiles with negative weights.

## 5. P4 — Binary Protocol, Security, & Observability

- **Binary Protocol (`apps/coordinator/engine/protocol.py`)**:
  - Implemented `SWB1` compact binary WebSocket frames (`DTYPE_UINT16`, `DTYPE_UINT8`) with strict bounds and 1 MiB cap, integrated into `benchmarks/lan_probe.py` and `benchmarks/relay.py`.
  - Measured via `benchmarks/protocol_benchmark.py`: 2.84× smaller / 16.39× faster decode-validate for 4096-element `uint16` tiles; 4.46× smaller / 42.27× faster for 4096-element `uint8` tiles.
- **Security & Verification (`apps/coordinator/engine/security.py`, `apps/coordinator/engine/verification.py`, `docs/security-threat-model.md`)**:
  - Added SHA-256 hashed scoped API tokens (`jobs:read`, `jobs:write`, `resources:read`), sliding-window rate limiting (`429 Retry-After`), secret redaction, and explicit verification status classification (`reference_matched`, `spot_checked`, `structurally_valid_unverified`, `verification_failed`).
  - Added opt-in deterministic `spot_check` verification (`verify="spot_check"`) that always verifies the first tile of an untrusted worker and quarantines workers on verification mismatch.
- **Observability & Packaging (`apps/coordinator/engine/observability.py`, `apps/coordinator/server.py`, `.env.example`, `pyproject.toml`)**:
  - Added structured redacted `EventRingBuffer`, DB health checks, privacy-preserving diagnostics endpoint, and `apps/coordinator/server.py` ASGI entry point.

## 6. P5 — Commercial Dashboard UX & Simulated Scaling

- **Dashboard (`apps/host-web/index.html`)**:
  - Preserved the dark mint visual identity and added Worker Reliability column in Device Network plus a new **Integrations** section with scoped API token issuance/revocation, live multi-job queue table, kernel catalog, and Python/CLI quickstart snippets.
- **Simulated Scaling (`benchmarks/scalability_bench.py`)**:
  - Measured coordinator overhead for 1–32 simulated workers (in-memory and WAL SQLite).
