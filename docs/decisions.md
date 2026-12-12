# Decision log
- V2.1 approved: centralized coordinator, CPU-first browser workers, one-tap consent, automatic pull tasks and adaptive scheduling.
- M0: single main branch + short-lived feature branches rather than permanent develop branch. Reduce merge overhead for four people. Lead may change this later.
- M0: no frontend dependency setup yet; use frozen HTML and local worker harness, React migration assigned to UI lane.
- M0: npm test script is dependency-free; pnpm workspace setup deferred until React packages exist. Python dependencies pinned for local smoke tests; no production security review yet.
- Private repository recommended; license choice pending team/college policy. No remote created or collaborators invited.
