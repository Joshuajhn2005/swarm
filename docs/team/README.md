# SWARM team onboarding

SWARM — Shared Workload Acceleration through Resource Mobilization.

Read the role assigned by the lead; each guide includes installation, Git clone, module path rules, implementation milestones, tests, handover and a copy-paste coding AI prompt.

| Role | File | First branch |
|---|---|---|
| Lead | 01-lead.md | feat/engine-job-lifecycle |
| Network | 02-network.md | feat/network-worker-handshake |
| UI | 03-ui.md | feat/ui-react-foundation |
| Runtime | 04-runtime.md | feat/runtime-browser-execution |

Read integration-contract-v1.md before code. Shared changes are lead-only. All teammates clone full repo; scope check and lead review govern changes merged into main, not OS filesystem permissions. Contributors can read/edit other files locally and write feature branches; GitHub personal-repo collaborators are not folder-limited. Don't treat CODEOWNERS as access control. Keep admin bypass for continuity, use only when needed and check CI manually. Do not give out credentials.

Daily: synchronize main, work on one owned issue, test, commit/push, update draft PR with evidence. At checkpoint lead reviews code/CI/scope and confirms known limitations. Keep branches small and independent. If a member cannot continue, lead can recover their remote branch.
