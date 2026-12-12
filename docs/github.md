# GitHub setup (remote not created)
Create an empty private GitHub repository named `swarm` under lead's account. Do not initialize with README. In extracted folder:
```powershell
git init -b main
git add .
git commit -m "chore: initialize SWARM engineering foundation"
git remote add origin https://github.com/YOUR-USERNAME/swarm.git
git push -u origin main
```
Invite three collaborators via Settings -> Collaborators. Create issues from team files; use small branches `feat/engine-lease-recovery`, `feat/network-handshake`, `feat/ui-shell`, `feat/runtime-benchmark` etc. Everyone branches from main; draft PR early, rebase or merge main frequently, no direct pushes to main by agreement. Simplification from earlier main/develop plan: one integration branch avoids double merges; approved prototype retained separately. Use squash merge by lead after CI passes and review. Configure a ruleset/branch protection requiring PR and CI when supported by your GitHub plan/repo visibility; private free repositories may not support enforcement. If unavailable enforce team convention and lead review manually. Do not require a sole unavailable reviewer or lock yourself out; preserve an admin recovery path. No remote credentials needed in this archive.

GitHub issues: use labels lane:engine, lane:network, lane:ui, lane:runtime, priority:mvp, priority:stretch, blocked, ready-for-review. Require run instructions in README and one test per acceptance criterion. CI is configured but not yet run on GitHub. Protect secrets and avoid uploading personal datasets. Keep prototype and production clearly separate.
