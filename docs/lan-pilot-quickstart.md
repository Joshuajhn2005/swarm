# SWARM LAN Pilot Developer Quickstart

Run an end-to-end developer workflow against an installed SWARM `0.2.1rc7` coordinator using a scoped API token, without touching the checkout.

## Prerequisites

- A Windows laptop with Python 3.12 or later, and a phone on the same Wi-Fi.
- The `swarm_platform-0.2.1rc7-py3-none-any.whl` file and a copy of `examples/lan_pilot_workflow.py` in a new working folder.

## 1. Install, start the host, and pair the phone

Open PowerShell in your working folder and run:

```powershell
Get-FileHash .\swarm_platform-0.2.1rc7-py3-none-any.whl -Algorithm SHA256
```

The hash should be `18AB94ED52EA8241FB03EA045E8573758283B33A427ABE422891E23E55CFB79C`.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .\swarm_platform-0.2.1rc7-py3-none-any.whl
$env:SWARM_DB = Join-Path (Get-Location).Path 'pilot.sqlite3'
.\.venv\Scripts\swarm-host.exe --port 8011
```

If Python is available as `python` instead of `py`, check `python --version` and run `python -m venv .venv`.

> **Windows antivirus note:** Some antivirus tools (e.g., Avast `IDP.Generic`) may flag unsigned `pip`-generated launcher stubs (`swarm-host.exe` / `swarm.exe`) as a heuristic false positive when they spawn Python and open a listening port. Do **not** disable antivirus; launch directly through the signed `python.exe` interpreter instead:
> - Host: `.\.venv\Scripts\python.exe -m benchmarks.launch --port 8011`
> - CLI: `.\.venv\Scripts\python.exe -m packages.swarm_cli <command>`

Keep that terminal open. The host console opens at `http://127.0.0.1:8011/host`. If prompted, enter the **Host control token** shown in that terminal. In **Pair devices**, select the laptop’s Wi-Fi IPv4 address and click **Generate pairing QR**. Scan it with the phone, open the worker page, and tap **Join**. Confirm the device appears under **Device Network** before running the example.

Keep Safari visible and the iPhone awake while contributing. On the iPhone XR
tested with RC2 and RC4, backgrounding or locking disconnected its workers.
Safari displays `"Sharing stopped when the page was hidden. Tap Join SWARM to reconnect."` — tap **Join SWARM** again to contribute.

## 2. Issue a scoped API token (host only)

Open a second PowerShell terminal in the same folder.

```powershell
$env:SWARM_ORIGIN = "http://127.0.0.1:8011"
$env:SWARM_HOST_TOKEN = Read-Host "Host control token"

.\.venv\Scripts\python.exe -I -m packages.swarm_cli --token $env:SWARM_HOST_TOKEN tokens create lan-pilot-app `
  --scopes resources:read jobs:write jobs:read --rate-limit 120
```

Save the returned `token` value as `SWARM_TOKEN` in the application's shell (do not commit or share it).

## 3. Complete two verified jobs

```powershell
$env:SWARM_TOKEN = Read-Host "Scoped API token"
.\.venv\Scripts\python.exe -I .\lan_pilot_workflow.py `
  --origin $env:SWARM_ORIGIN `
  --size 64 `
  --jobs 2 `
  --verify spot_check `
  --output .\last-result.bin `
  --report .\workflow-evidence.json
```

Both jobs should report `reference_matched`, and the final line should show `"same_contributor_session": true` and `"jobs_completed": 2`. Keep `workflow-evidence.json` and record any setup or pairing step where you needed help. Leave the phone connected between the two jobs. To exercise queue cancellation and older result retrieval, add `--demo-queue-cancel` to the command.

## 4. Revoke the token and stop the pilot

```powershell
.\.venv\Scripts\python.exe -I -m packages.swarm_cli --token $env:SWARM_HOST_TOKEN tokens revoke "<token_id>"
Remove-Item Env:SWARM_TOKEN,Env:SWARM_HOST_TOKEN
```

Tap **Disconnect** on the phone, then press **Ctrl+C** in the host terminal when finished.

## 5. Return the pilot result

Send `workflow-evidence.json` to the project owner. Include the Windows and phone browser versions, whether installation and pairing worked without help, and any step you had to retry. If a step failed before the report was written, include the step and the error message. Remove tokens and join codes from anything you share.

## Terminal-only workflow (`0.2.1rc7`)

With `0.2.1rc7` installed, use the same scoped `SWARM_TOKEN` and
`SWARM_ORIGIN` settings. Leave a compatible contributor paired, and set `SWARM_DB`
in the coordinator's environment to enable keyed submissions. Generate a fresh
key for each new job and keep it until you receive a job ID.

Run `swarm check` first (requires `resources:read`; exits `0` when SQLite is
healthy and at least one non-quarantined Monte Carlo worker is connected):

```powershell
swarm check
$requestKey = [guid]::NewGuid().ToString('N')
$job = swarm submit monte-carlo.v1 --size 256 --iterations 1024 --idempotency-key $requestKey | ConvertFrom-Json
swarm watch $job.job_id
$reference = '536bab12c9aea79a8f1b16f920027235b065a81e77d7638f9f7a5338c072b058'
swarm result $job.job_id --output grid.bin --expect-sha256 $reference
```

`swarm watch` prints status and committed tiles as they change. It exits with
status `0` after completion and `1` after failure, cancellation, or an API error.
Pressing Ctrl+C exits the watcher with status `130`. The job keeps running.
The command reconnects up to three times by default. Change that budget with
`--reconnect-attempts`. If the downloaded bytes differ from `--expect-sha256`,
`swarm result` exits with status `1` and preserves any existing `grid.bin`.

## Handling submission timeouts and lost responses

`0.2.1rc7` supports durable [keyed submissions](integration-api.md#recover-a-submission-after-a-lost-response) (`--idempotency-key` / `idempotency_key`) when `SWARM_DB` is configured: retrying with the same key returns the existing job instead of creating a duplicate. For **unkeyed** submissions (or memory-only mode), `POST /api/v1/jobs` is **not idempotent** and `SwarmClient.submit()` sends **one** HTTP request with no automatic retries.

If an unkeyed `submit()` raises `TimeoutError`, `ConnectionError`, or drops before returning a response:

1. **Do not automatically resubmit.** The coordinator may already have accepted and queued the job.
2. List recent jobs owned by your token:
   ```powershell
   .\.venv\Scripts\python.exe -I -m packages.swarm_cli jobs --limit 10
   ```
   (or call `client.jobs(limit=10)` in Python).
3. If you can identify the job unambiguously, attach to it with `client.status(job_id)`, `client.wait(job_id)`, or `client.result(job_id)` as appropriate. Identical submissions can look the same in the job listing.
4. Only submit a new job after confirming that the coordinator did not accept the request. If you cannot distinguish it from other submissions, leave the retry pending and ask the host to check. A missing match in the first listing can mean the original request is still in progress.

Keep automatic retries disabled for unkeyed submissions.

## Common errors

| Error | Cause | Action |
| --- | --- | --- |
| `HTTP 401` | Invalid, expired, or revoked token | Create a fresh scoped token with `tokens create` |
| `HTTP 403` | Token missing required scope (`resources:read`, `jobs:write`, `jobs:read`) or cross-owner access | Recreate the token with the needed scopes or use the owning token |
| `HTTP 409` | No compatible worker connected for the kernel/backend policy, or result requested for an incomplete/cancelled/failed job | Pair a compatible worker and retry; check `client.resources()` first |
| `HTTP 429` | Per-token rate limit or `SWARM_MAX_QUEUE_DEPTH` reached | Wait for `Retry-After` or queue drain before submitting |
| `TimeoutError` on `submit()` | Response did not arrive within client timeout | Follow the recovery steps above; do **not** auto-retry |
