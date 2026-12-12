# Lead — engine and integration

Owned paths: apps/coordinator/engine/, benchmarks/, packages/protocol/, docs/, .github/

First deliverables: Implement job/tile lifecycle and host-only baseline; add lease recovery, then fixed-batch and adaptive pull scheduler. Own integration and architecture decisions.

Acceptance: Run python tests and scheduler demo. Add deterministic scheduler simulations, late result, cancellation and failure tests.

Independence: Networking/runtime owners supply interfaces; simulated workers unblock you.

Before every PR: update run commands, tests, known limitations and next action. Lead is fallback owner. Commit work to a remote feature branch frequently; no private unshared dependencies.
