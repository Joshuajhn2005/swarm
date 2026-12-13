# SWARM — M1 integration contract (proposed baseline)

SWARM = Shared Workload Acceleration through Resource Mobilization. Architecture V2.1 stays unchanged. One coordinator, trusted LAN, browser CPU, one in-flight tile per worker (one slot for M1). M0 assets are not integrated. The following additions are proposed for lead approval in the onboarding PR; no server routes or interfaces are claimed implemented by this document.

## Ownership and dependency direction

- Lead: `apps/coordinator/engine/`, `benchmarks/`, shared `packages/protocol/`, root dependency/config files, `.github/`, shared integration tests/docs. Only the lead changes contracts and merges main.
- Network: `apps/coordinator/main.py`, `api/`, `networking/`, `persistence/`, `packages/worker-client/`, `tests/network/`, `docs/modules/network/`. Transport and storage, not scheduling. Worker-client JS transport can be exercised with fake runtime.
- UI: `apps/host-web/`, `apps/worker-web/`, `packages/ui/`, `packages/mock-services/`, `docs/modules/ui/`. UI state and adapters, not compute or auth logic. Per-app dependencies/lockfiles owned by UI; root config changes requested from lead.
- Runtime: `packages/worker-runtime/`, `packages/compute-kernels/`, `tests/runtime/`, existing `tests/js/kernel.test.mjs`, `docs/modules/runtime/`. Local computation only, not WebSocket or rendering UX. Add Node tests under tests/runtime and request CI integration from lead.

## Wire protocol

Use existing `packages/protocol/worker-message.schema.json` exactly. Envelopes `{v:1,type,payload}`. Only `mandelbrot.v1` supported by v1 task.assign. Monte Carlo, batches, job events, cancellation messages and reconnect credentials require lead-approved versioned extensions. No unknown fields. No arbitrary JavaScript payload. Use the schema fixtures. `worker.hello` -> `worker.accepted` -> automatic `worker.ready` -> `task.assign` or `worker.idle` -> `task.result` or `task.failed` -> `task.ack` (result/failure handled) -> next ready. Heartbeats independently while active. Worker sends `worker.leave` and stops compute on disconnect; server expires unfinished leases. One slot at M1, even though schema allows up to four. No ready before previous ack. Idle retry timer bounded and canceled on leave. Send typed array as JSON array of numbers, not typed-array object. Worker accepts only assigned job/task/attempt IDs; coordinator binds worker ID to connection. Server measures lease expiry using monotonic time; persist recoverable state, not raw monotonic deadlines, later.

## Engine port (Python, synchronous calls serialized by coordinator)

Lead publishes `apps/coordinator/engine/service.py` later. Network builds a fake adapter with these same method signatures, owns connection IO, invokes port through a single serialization boundary. No await inside engine state mutation and no network I/O in engine. Avoid blocking the event loop with long computation. Engine holds job state and decides every transition. `create_job(input: dict) -> dict` returns job snapshot (input below); `get_job(job_id: str) -> dict`; `list_jobs() -> list[dict]`; `on_worker_join(worker_id: str, kernels: list[str], slots: int) -> None`; `on_worker_ready(worker_id: str, free_slots: int, now: float) -> dict` returns full task.assign or worker.idle envelope; `on_worker_result(worker_id: str, payload: dict, now: float) -> dict` returns task.ack envelope; `on_worker_failed(worker_id: str, payload: dict, now: float) -> dict` returns task.ack envelope; `on_worker_leave(worker_id: str, now: float) -> None`; `tick(now: float) -> None`; `cancel_job(job_id: str) -> dict`. All `now` values are server monotonic seconds. Invalid input raises ValueError; missing job raises KeyError. First integration uses one active job, no automatic resume after server restart until persistence gate. Lead owns testable semantics and result aggregation; network owns persistence adapter design, approved before integration.

## Browser runtime port

Runtime publishes `packages/worker-runtime/runtime.mjs` exporting `createRuntime()` returning `run(assignmentPayload) -> Promise<{iterations:number[],compute_ms:number}>`, `stop() -> void`, `benchmark() -> Promise<{compute_ms:number,pixels:number}>`. `run` checks kernel and geometry, one active task; stop terminates worker, rejects pending run and prevents late publication. `benchmark` uses fixed 64x64 tile, max_iterations 512, same algorithm, no fabricated speed. Can run benchmark after consent before first ready; v1 does not transmit benchmark data, so server infers measured throughput from completed results. Later expand protocol deliberately. Runtime must not open network connections. Existing worker.mjs and mandelbrot.mjs remain supported. Network's worker-client owns automatic message exchange and invokes runtime; its `connect({url,joinToken,runtime,onState})` returns `{disconnect()}`; `onState` reports `connecting|connected|computing|disconnected|error`, with optional safe message. UI only calls connect after Join and disconnect on leave. At M1 these adapters may be fakes in isolated harnesses. No permission to run until explicit Join, no silent background execution.

## Host mock/REST boundary (M1 draft)

All payloads JSON. Real server enforces host credentials separately from worker tokens; no host actions available using worker token. Localhost host-only access for M1, trusted LAN worker endpoints; do not expose server to public Internet. Network and lead agree authentication and origin policy before cross-device test. UI uses a mock implementation of the following methods and maps to REST later; no change to SWARM-Final.html.

| Method | Route | Input | Response |
|---|---|---|---|
| createSession | POST /api/v1/sessions | `{}` | `{session_id,join_url,expires_at}` |
| createJob | POST /api/v1/jobs | `{kernel:"mandelbrot.v1",image_width,image_height,max_iterations}` | Job |
| listJobs | GET /api/v1/jobs | none | `{jobs:[Job]}` |
| getJob | GET /api/v1/jobs/{id} | none | Job |
| cancelJob | POST /api/v1/jobs/{id}/cancel | `{}` | Job |
| listWorkers | GET /api/v1/workers | none | `{workers:[Worker]}` |
| subscribe | WS /ws/host (later) | authenticated host | `{v:1,type:"host.snapshot",payload:{jobs:[Job],workers:[Worker]}}` |

Job = `{job_id,kernel,status,total_tasks,committed_tasks,created_at,elapsed_ms,error}` where status is `queued|running|completed|cancelled|failed`, error is string or null, counts nonnegative and committed <= total. M1 image dimensions 1..2048 and max_iterations 1..4096 (smaller jobs for tests); split into <=64x64 tiles, clipped edges; no overlap. Worker = `{worker_id,status,slots,completed_tasks,throughput_pixels_per_s}` with status `connected|computing|disconnected`; throughput is measured or null. created_at/expires_at UTC ISO timestamp; elapsed_ms monotonic duration. Progress = committed_tasks/total_tasks; never count retries as additional progress. UI displays unimplemented actions as simulated or unavailable. Results download, pause/resume, event logs, benchmark API and GPU indicators require later approved contracts, not invented live routes. Mock can demonstrate them clearly as simulation. Host snapshot is separate from worker schema. REST errors use HTTP 400/401/403/404/409/422/429 as appropriate; safe message, no credentials. No real benchmark claim until tested physical devices.

## Integration order

1. Runtime real local deterministic tile + cancellation; engine simulated workers; network fake engine; UI mock. 2. Lead runs engine+transport with test clients; worker client connects fake then real runtime. 3. Host and phone on same authorized private LAN, explicitly consent, use tested QR URL, verify returned pixels. 4. Host plus external worker render same image, compare output and real timing. 5. Add leases/persistence/adaptive scheduling and expand contracts after baseline. Every lane can start without the others. M1 port and host contract may be adjusted only via lead-approved PR before integration.
