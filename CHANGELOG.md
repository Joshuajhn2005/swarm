# Changelog

All notable changes to SWARM (`swarm-platform` / `@swarm/sdk`) are documented here.

## [1.0.0] — 2026-12-21 (SWARM v1.0 LAN)

First stable release for **trusted local Wi-Fi (LAN)** distributed computing. Built from and verified against the `0.2.1rc7` release candidate (identical runtime code; version finalized to `1.0.0`).

### Added
- **Versioned Developer API v1** (`/api/v1/health`, `/resources`, `/kernels`, `/jobs`, `/events`, `/result`, `/cancel`, `/pause`, `/resume`, `/tokens`, `/diagnostics`).
- **Python SDK (`swarm`), JS/TS SDK (`@swarm/sdk`), and CLI (`packages.swarm_cli`)** including `check`, `submit --idempotency-key`, `watch`, `result --expect-sha256`, `filter-frame`, and `examples/lan_pilot_workflow.py`.
- **Persistent SQLite job queue & recovery** with priority ordering, restart resume from committed tiles, `activated_at`/`deadline_at` persistence, background deadline/lease/grace maintenance loop, 60-second worker-loss grace period, and TTL-based result/tile/input retention pruning (`SWARM_RESULT_TTL_SECONDS`).
- **Durable idempotency keys** for `POST /api/v1/jobs` when `SWARM_DB` is configured, preventing duplicate job enqueue on uncertain retries.
- **Scoped API tokens** (`tok:{token_id}` principals) with `resources:read`, `jobs:write`, `jobs:read`, per-token rate limiting, owner isolation, and live revocation checks on SSE progress streams.
- **Heterogeneous CPU + WebGPU scheduling** with automatic device calibration, physical participant grouping, adaptive batching (up to batch size 3 observed on RTX 3050 WebGPU), and clean CPU fallback.
- **GIL-free spot-check verification** (`apps/coordinator/engine/verify_worker.py`) with response deadline (`SWARM_VERIFIER_TIMEOUT_S`), kill/restart recovery on hang/crash/malformed responses, and non-penalizing retry so healthy contributors keep their reliability score.
- **Isolated `sqlite_tile_write_ms` / `spot_check_ms` / `protocol_decode_ms` / `result_validation_ms` telemetry**.
- **Clear mobile Safari lifecycle UX**: displays `"Sharing stopped when the page was hidden. Tap Join SWARM to reconnect."` when backgrounded or locked, plus accurate confirmed tile/cell counts.
- **Three allowlisted deterministic kernels**: `monte-carlo.v1`, `mandelbrot.v1`, and `convolution.v1`.
- **WAL-safe SQLite backup helper** (`scripts/backup_db.py`) and verified `0.2.0` → `0.2.1rc1` → `0.2.0` upgrade/rollback path.

### Fixed (since `0.2.0` / RC series)
- Legacy `job_results.verification_status` backfill during SQLite schema migration (`0.2.1rc1`).
- Event-loop blocking during pure-Python Monte Carlo `spot_check` verification (`0.2.1rc5`, status poll max latency dropped from `>15,000 ms` timeout to `26.26 ms`).
- Hung/crashed verifier recovery without penalizing healthy contributors (`0.2.1rc6`).
- Windows chunked HTTP progress-stream connection resets on terminal SSE events (`0.2.1rc7`).
- Documentation accuracy for durable idempotency keys, `0.2.1rc7` CLI commands, and Windows antivirus heuristic workaround (`python.exe -m benchmarks.launch` / `python.exe -m packages.swarm_cli`).

### Verified Baseline
- **Automated:** Python `pytest -q -rs` (`158 passed, 0 failed, 0 skipped, 1 warning`); JavaScript `npm test` (`50 passed, 0 failed, 0 skipped`).
- **Physical LAN (`0.2.1rc7`, Lenovo RTX 3050 + iPhone XR Safari):** passed end-to-end installation, Wi-Fi QR pairing, `check`, two consecutive `spot_check` jobs + queue cancellation, heterogeneous `1024 × 1024` (`7.562 s` connected, `7.140 s` phone-lock recovery, `0` duplicate rows, `reference_matched`), token revocation, and clean shutdown.
