# SWARM architecture

## Current implementation

The runnable prototype is a single-process FastAPI coordinator. The
`benchmarks/lan_probe.py` module currently combines the host REST endpoints,
LAN WebSocket lifecycle, local pairing, relay bridge, scheduling integration,
and result reporting. It delegates lease, retry, aggregation and result state
to `apps/coordinator/engine/service.py`, and durable state to
`apps/coordinator/engine/job_store.py`.

| Boundary | Current owner | Responsibility |
| --- | --- | --- |
| Coordinator integration | `benchmarks/lan_probe.py` | Host control, worker connection lifecycle, validation, execution timing, reports |
| Computation engine | `apps/coordinator/engine/` | Job state, task leases, retries, result commits and recovery |
| Scheduling | `benchmarks/batch_scheduler.py` | Single, fixed and adaptive result batches |
| Protocol | `packages/protocol/` and `benchmarks/lan_validation.py` | Strict versioned JSON envelopes and validation |
| Worker runtime | `packages/worker-runtime/` | Browser Web Workers, consent, calibration, task execution and disconnect behavior |
| Kernels | `packages/compute-kernels/` | Deterministic Mandelbrot and Monte Carlo tile computation |
| Host experience | `apps/host-web/index.html` | Dashboard, Compute Studio, pairing, history and benchmark controls |
| LAN worker experience | `benchmarks/lan_worker.html` | Mobile-friendly pairing, contribution controls and browser workers |
| Internet relay prototype | `benchmarks/relay.py` and `benchmarks/remote.py` | Private WebSocket rendezvous that does not expose coordinator routes |

Physical browser sessions are distinct from logical worker connections.
The browser generates a random participant nonce after consent; the host
groups those connections into an ephemeral session ID scoped with the
connection address and host token. The nonce is not an authorization
credential. A session can own multiple logical workers, and each logical
worker is scheduled independently. Connected workers remain idle between
jobs and receive work only when a compatible allowlisted kernel is active.

The main browser coordinator is a single process. Its in-memory worker
connections and host token are not a multi-host service. SQLite preserves job
results and retry state across coordinator restarts; participants reconnect
after restart. The relay prototype forwards a short-lived invitation but
does not provide end-to-end encryption or malicious-worker protection.

## Intended module boundaries

As the prototype stabilizes, keep the existing interfaces while separating
these responsibilities into application modules:

1. **Host API** authenticates local control requests and validates job
   requests for allowlisted kernels.
2. **Engine** owns job and task state transitions, leases and correctness.
3. **Scheduler** chooses compatible workers and bounded task batches using
   measured throughput and communication data.
4. **Transport** authenticates a connection, binds worker identity to that
   connection and handles LAN or trusted relay delivery.
5. **Runtime** requests explicit consent, calibrates within a contributor
   limit and executes only built-in kernels.
6. **Persistence** stores committed results and durable job metadata; it does
   not store join credentials or participant network addresses.
7. **Interfaces and SDKs** submit supported jobs, expose progress and allow
   cancellation without accepting arbitrary code.

Do not split services or change the storage model without profiling evidence
and regression coverage. The current SQLite and single-process design is
appropriate for a local prototype, not for public multi-tenant deployment.

## Explicit limitations

SWARM distributes individual supported computations. It does not merge
operating-system RAM, automatically speed up unrelated desktop software or
run contributor-provided executables. CPU execution is implemented. The
Monte Carlo kernel has a WebGPU path with CPU fallback. Brave on the RTX 3050
matched the CPU reference. Physical execution with three resource types in
one job remains pending. The local job API and Python SDK support built-in
kernels. Public HTTPS relay operation and application-specific plugins remain
separate gates. Mobile browsers may pause hidden tabs. The worker page stops
contribution when it becomes hidden.
