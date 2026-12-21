# Worker wire contract v1
Canonical schema: `packages/protocol/worker-message.schema.json`.
Envelopes use `{v:1,type,payload}`. Unknown fields are rejected. The current
LAN coordinator exposes `/ws/worker`; local host operations use authenticated
`/benchmark/*` endpoints rather than the proposed `/api/v1/*` routes. The
relay forwards a worker connection and does not expose host control routes.
The project still uses JSON; binary result frames remain a future protocol
version or negotiated extension.

`worker.hello.backend` optionally declares a preference for `cpu` or
`webgpu`. `task.result.backend` optionally reports which backend ran that
tile. Older workers can omit both fields. The coordinator treats missing
result reports as unreported, keeps backend counts only for committed tiles,
and stops treating a WebGPU slot as preferred once it reports CPU fallback
on Monte Carlo. Neither field grants access or authenticates the computation.

For jobs with an explicit backend policy, `task.assign.backend` names the
required backend. A worker must use that backend and return its identifier
in `task.result.backend`, or report failure if it cannot execute the
assignment. The coordinator checks the backend before committing results.
Automatic jobs omit the assignment field for compatibility with older workers.

Worker flow: `worker.hello` -> `worker.accepted` -> heartbeat/ready -> assign
or idle -> compute -> result/failed -> acknowledgement -> ready. Each browser
logical worker uses one in-flight task. Fixed or adaptive scheduling can
bundle one to four task/result messages in arrays. The coordinator binds the
worker ID to its accepted connection and rejects mismatched task, attempt or
worker identities. Lease expiry is evaluated with the coordinator clock;
disconnect immediately requeues unfinished assignments with new attempt IDs.
Result dimensions, value ranges and commit uniqueness are checked before
aggregation. SQLite persistence and bounded retry behavior are implemented
and covered by automated tests.

The protocol validates structure; it does not independently recompute every
contributor result. For deterministic Mandelbrot jobs, the completed aggregate
is checked against the known reference digest where one is registered.
Monte Carlo reference digests are likewise checked for registered settings.
Unregistered settings may have no reference digest. A digest mismatch detects
an incorrect aggregate but does not identify or repair a malicious worker's
tile.

Version policy: additive changes only when all consumers updated (strict schema); breaking changes require new v and tests. Lead approves shared changes. M0 schema is draft until real two-device handshake tested.


## Live LAN probe extensions

The experimental worker endpoint supports `mandelbrot.v1` and
`monte-carlo.v1` using the existing tile geometry. For Monte Carlo,
`max_iterations` means samples per cell and result `iterations` contains
hit counts. The worker declares support through `worker.hello.kernels`.

Fixed and adaptive scheduling can wrap one to four existing v1 assignment
messages in a JSON array. The worker returns the same number of v1 result
messages in assignment order. The coordinator checks each identity before
handling the tiles and returns acknowledgements in the same order. Single
mode preserves the original object messages.

Host operations require the local-only host token. Pause drains assigned
tiles. Cancellation closes worker sockets. Pairing links place the short-lived
worker join code in the fragment, and the browser clears the fragment after
prefilling it. A worker starts only after explicit consent.
