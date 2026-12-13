# Initial GitHub issues (lead copies these into Issues)

Do not open implementation PRs until onboarding patch is merged. Assign actual GitHub usernames after invitation acceptance. Each issue links to the role guide and integration contract. One issue per first checkpoint; subsequent work is separate issue/branch.

## M1-ENG — Core job lifecycle and deterministic task assignment
Owner: lead. Branch: `feat/engine-job-lifecycle`. Read `docs/team/01-lead.md` and `docs/team/integration-contract-v1.md`.
- [ ] Validated job creation and tile partitioning, one active job.
- [ ] Engine port with one-slot pull, lease, stale/duplicate validation, cancel and aggregation.
- [ ] Tests using simulated workers, correct output and failure scenarios.
- [ ] Handover commands and test evidence; no real speed claims until integration.

## M1-NET — Trusted LAN worker handshake with fake engine
Owner: member 2. Branch: `feat/network-worker-handshake`. Read `docs/team/02-network.md` and `docs/team/integration-contract-v1.md`.
- [ ] Expiring session token and validated hello/accepted handshake.
- [ ] Automatic ready/assign/result/ack/idle with fake engine and runtime, one slot.
- [ ] Heartbeat, disconnect, malformed/unauthorized message tests and cleanup.
- [ ] Fake transport harness, run instructions and evidence. Actual QR/device integration after lead approves dependency/auth setup.

## M1-UI — React app shells and mock adapter
Owner: member 3. Branch: `feat/ui-react-foundation`. Read `docs/team/03-ui.md` and `docs/team/integration-contract-v1.md`.
- [ ] Host and worker React/TypeScript shells preserving approved reference.
- [ ] Typed mock adapter, empty/running/join/disconnect/error scenarios, clear simulation badge.
- [ ] Minimal worker Join/Connected/Disconnect, no background compute.
- [ ] Both apps build, responsive screenshot evidence and run instructions; no backend dependency.

## M1-RT — Deterministic CPU runtime and cancellation
Owner: member 4. Branch: `feat/runtime-browser-execution`. Read `docs/team/04-runtime.md` and `docs/team/integration-contract-v1.md`.
- [ ] Existing Mandelbrot deterministic semantics and boundary tests preserved.
- [ ] Local runtime run/stop/benchmark port, one Web Worker slot.
- [ ] Plain numeric result array, real timing, cancellation and no late result tests.
- [ ] Standalone playground evidence, run instructions; physical phone test at approved LAN gate.

For all PRs: include issue link, exact test commands and output, changed files, limitations, screenshot or logs where relevant, and next step. Lead checks scope and CI before merge. Do not edit shared files without lead-owned PR.
