# Milestones (verification gates)
M0: local health, reference UI, isolated kernel and leases, contract fixture tests, GitHub CI green after push.
M1: real physical Android/laptop browser executes deterministic task with explicit consent and stop control; compare known output.
M2: two devices on trusted LAN exchange versioned tasks and results; invalid token/message rejected; actual QR pairing.
M3: host + two external workers complete same fractal as host-only; dynamic join, throughput from committed tasks only.
M4: fixed vs adaptive batch scheduler compared with fair baseline; measured end-to-end time and repeated runs, network overhead included.
M5: disconnect mid-task, retry, reject stale/duplicate results, recover persisted completed tasks on coordinator restart; bounded retries.
M6: host UI and mobile worker UI connected to actual API; pause/cancel, sound opt-out, mock vs real labels.
M7: second deterministic workload (Monte Carlo), final research and repeated benchmarks. Report median/variability, device models, settings and failures; do not claim speedup if absent.
Stretch: ray tracing, WASM, secure-context WebGPU, video. No arbitrary applications.

M0 unit checks are not evidence for real cross-device performance. CI, browser visual tests and hardware runs need separate evidence.
