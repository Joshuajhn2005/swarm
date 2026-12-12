# Member 2 — transport and persistence

Owned paths: apps/coordinator/api/, networking/, persistence/, main.py

First deliverables: Implement scoped sessions and QR link, worker WebSocket handshake and heartbeat, then SQLite repository and restart recovery adapter. Do not modify scheduler internals.

Acceptance: Mock worker clients + API tests; actual two-device LAN pairing and invalid/expired token tests.

Independence: Engine stub accepts message fixtures; lead owns state transitions.

Before every PR: update run commands, tests, known limitations and next action. Lead is fallback owner. Commit work to a remote feature branch frequently; no private unshared dependencies.
