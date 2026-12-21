# SWARM Commercial Security & Threat Model

## Scope and Trust Model

SWARM treats both **workload submitters** (local applications / API token holders) and **computational contributors** (browser/WebSocket workers over LAN or relay) as potentially untrusted or faulty.

## Assets

1. **Host control authority** (`HOST_TOKEN`, single-use `launch_ticket`, SQLite database `swarm.sqlite3`).
2. **Scoped API tokens** (`swm_...`, stored only as SHA-256 hashes in `api_tokens`).
3. **Worker join authority** (ephemeral `JOIN_TOKEN` / 15-minute expiry, one-use 64-hex relay invitations).
4. **Job inputs, intermediate tiles, and aggregated outputs** (`job_results`).
5. **Host and contributor compute / memory availability**.

## Threat Matrix & Mitigations

| Threat | Vector | Mitigation Implemented | Residual Limitation |
| --- | --- | --- | --- |
| Arbitrary remote code execution | Malicious job submission or worker payload | Allowlisted deterministic kernels only (`mandelbrot.v1`, `monte-carlo.v1`, `convolution.v1`); strict Pydantic `extra="forbid"` + JSON Schema validation. | New kernels require reviewed host + runtime code deployment. |
| Unauthorized API usage / privilege escalation | Stolen or over-broad token | Localhost-only host control (`is_local`), scoped API tokens (`jobs:read`, `jobs:write`, `resources:read`), constant-time `compare_digest`, revocation. Scoped tokens cannot mint tokens or read diagnostics. | Loopback HTTP assumes local OS user isolation; remote API access requires an explicit TLS reverse proxy. |
| API flooding / DoS | High-rate polling or huge payloads | Per-token sliding-window rate limiter (`429 Retry-After`), strict bounds on grid dimensions (`<=2048`), iterations (`<=4096`), and binary frames (`<=1 MiB`). | Single-process coordinator shares one event loop; extreme connection floods depend on upstream proxy limits. |
| Malicious or corrupted worker results | Tampered pixel/byte output | Structural bounds validation, optional randomized/adaptive `spot_check` host recomputation, automatic worker quarantine (`reliability_score = 0`, socket closed `1008`), registered reference SHA-256 verification. | Without `verify="spot_check"` or a registered reference digest, results are explicitly labelled `structurally_valid_unverified` — never claimed trusted. |
| Replay / stale attempt hijacking | Replaying old `task.result` or join tokens | Per-attempt UUID (`attempt_id`), worker-socket binding (`worker_id` bound to WS), relay invitation SHA-256 consumed atomically on first `worker.hello`. | Relay operator can observe cleartext task/result frames; E2E payload encryption remains future work. |
| Participant slot exhaustion | Multiple browser tabs bypassing limits | Cryptographic `participant_nonce` + client IP grouping; `ResourceManager` enforces `worker_budget` per participant. | Incognito tabs with forged nonces from the same LAN IP still count against global `MAX_WORKERS`. |
| Credential leakage | Logs, status snapshots, diagnostics | `SecretRedactor` scrubs `HOST_TOKEN`, `JOIN_TOKEN`, `SWARM_RELAY_KEY`; `/api/v1/diagnostics` omits IPs, tokens, and raw job data. | Operators must protect `.env` and `stdout` startup banners locally. |

## Verification Classification

SWARM distinguishes four explicit verification states in reports and API headers (`X-Verification-Status`):

- `reference_matched`: Full output SHA-256 matches an independently computed reference digest.
- `spot_checked` / `fully_verified`: Selected tiles (or all tiles) were recomputed and verified byte-for-byte by the coordinator.
- `structurally_valid_unverified`: All tiles passed shape and numeric range checks, but neither a reference digest nor spot checks verified mathematical correctness.
- `checksum_mismatch` / `verification_failed`: Output failed deterministic verification; offending workers are quarantined when detected by spot checks.
