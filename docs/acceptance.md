# Milestones (verification gates)
M0: local health, reference UI, isolated kernel and leases, contract fixture tests, GitHub CI green after push.
M1: real physical Android/laptop browser executes deterministic task with explicit consent and stop control; compare known output.
M2: two devices on trusted LAN exchange versioned tasks and results; invalid token/message rejected; actual QR pairing.
M3 passed on 13 December 2026. The Windows laptop joined after 11 commits and completed 212 tiles. The iPhone XR completed 44. The combined fractal matched the host-only checksum. Throughput counts committed pixels only. See the [two-device procedure and results](research/m3-multi-device.md).
M4: compare fixed and adaptive batching against a single-tile baseline. Measure repeated end-to-end runs including network overhead. Implementation and laptop loopback comparison verified. Two-device Wi-Fi measurements are pending. See the [M4 benchmark](research/m4-scheduler-benchmark.md).
M5 passed in automated recovery checks. A forced coordinator process restart retained the committed tile, invalidated the in-flight attempt, and completed the same job. Tests cover duplicate results and bounded retries across restarts.
M6: verified three 512 × 512 laptop and iPhone XR jobs on Wi-Fi on 14 December 2026. All screenshots show 64/64 tiles and matching reference checksums; two consecutive jobs completed without reconnecting, with both devices contributing to each. The [saved run evidence](research/m6-lan-demo.md) records the original SQLite report and the two screenshot follow-ups. Automated coverage exercises participant grouping and automatic job starts across persistent connections. A controlled laptop-only versus paired timing comparison and physical mid-job disconnect recovery remain pending.
M7: Monte Carlo implemented and checked against an independent reference. Repeated laptop loopback runs agree across scheduling modes. Physical results are pending. See the [Monte Carlo benchmark](research/m7-monte-carlo.md).
WebGPU: the browser Monte Carlo checksum and offset tile matched the CPU reference on the RTX 3050 on December 15, 2026. The coordinator records reported backend counts on committed tiles. API tests cover separate CPU and WebGPU declarations across consecutive jobs. A physical mixed resource job completed with contributions from the laptop CPU, laptop WebGPU and phone CPU. The controlled performance comparison remains pending.

Resource allocation: adaptive scheduling parks extra slots per participant and backend near the tail of the queue, with separate thresholds for parking and reactivation. The automated policy test covers reactivation and primary slot loss. Post-join browser worker creation and thermal adaptation are separate work.

Adaptive timing observations also carry into an immediately following job with
identical settings for workers that stay connected. Timing expires after 30
seconds and is dropped when a slot disconnects or falls back to CPU.

The laptop's CPU and WebGPU slots jointly completed Monte Carlo job
`bd59e842` with a matching checksum. The phone disconnected before the job
started. The [WebGPU notes](research/webgpu-monte-carlo.md) record the split
and the procedure for the three-resource trial.

Application integration: the versioned local API accepts supported jobs, reports progress, cancels the current job and serves its completed grid. Automated API tests cover consecutive jobs with connected workers, authorization and result retrieval. A standard library Python SDK and benchmark client are included.

Stretch: ray tracing, WASM, secure-context WebGPU computation, video. No arbitrary applications.

M0 unit checks are not evidence for real cross-device performance. CI, browser visual tests and hardware runs need separate evidence.
