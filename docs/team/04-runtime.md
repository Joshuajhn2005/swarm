# Member 4 — runtime

Owned paths: packages/worker-runtime/, packages/compute-kernels/

First deliverables: Extend standalone Web Worker sandbox to lifecycle, benchmark, slots and cancellation. Add Monte Carlo with deterministic seeds; integrate worker transport adapter later; WASM/WebGPU optional.

Acceptance: Node kernel tests, browser sandbox, known output and split invariance, cancellation. Test physical phone in foreground.

Independence: Use local fixture tasks and stub transport; no coordinator needed for kernel tests.

Before every PR: update run commands, tests, known limitations and next action. Lead is fallback owner. Commit work to a remote feature branch frequently; no private unshared dependencies.
