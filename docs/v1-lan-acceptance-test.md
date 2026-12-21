# SWARM v1.0 LAN — Final Physical-Device Acceptance Test

**Candidate under test:** `swarm_platform-0.2.1rc7-py3-none-any.whl`
**Wheel SHA-256:** `18AB94ED52EA8241FB03EA045E8573758283B33A427ABE422891E23E55CFB79C`
**Bundle:** `dist/rc-0.2.1rc7/SWARM-0.2.1rc7-LAN-Pilot.zip`
**Scope:** Trusted local Wi-Fi (LAN) only. Internet/relay expansion (v2.0) starts **only after** all physical criteria below pass.

---

## Automated Verification (already passed — separate from physical testing)

- **Python regression suite:** `pytest -q -rs` → `158 passed, 0 failed, 0 skipped, 1 warning` (`96.55 s`).
- **JavaScript test suite:** `npm test` → `50 passed, 0 failed, 0 skipped` (`2.64 s`).
- **Installed wheel smoke check:** `scripts/check_installed_swarm.py` + `uv pip check` → passed on `0.2.1rc7`.
- **Installed loopback pilot rehearsal** (`dist/rc-0.2.1rc7/pilot-loopback.json`):
  - Two consecutive `monte-carlo.v1` jobs on one Node CPU session (`reference_matched`, `same_contributor_session: true`).
  - Queued job cancelled cleanly without disturbing the active job.
  - Older result remained downloadable with identical SHA-256 after newer jobs finished.
  - Zero Windows progress-stream connection resets.

---

## Physical-Device Acceptance Test (~10 minutes)

**Devices needed:**
1. Windows laptop (Python 3.12+; optional RTX 3050 Chrome/Edge WebGPU tab)
2. Physical **iPhone XR** (Safari on the same Wi-Fi network — e.g. `192.168.1.x`)

### Step 1 — Install and start RC7 host (Terminal 1)

```powershell
$testDir = "C:\swarm-v1-test"
New-Item -ItemType Directory -Force -Path $testDir | Out-Null
Expand-Archive -Force "D:\SWARM\SWARM-Foundation\dist\rc-0.2.1rc7\SWARM-0.2.1rc7-LAN-Pilot.zip" -DestinationPath $testDir
Set-Location $testDir

Get-FileHash .\swarm_platform-0.2.1rc7-py3-none-any.whl -Algorithm SHA256
# Expect: 18AB94ED52EA8241FB03EA045E8573758283B33A427ABE422891E23E55CFB79C

py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .\swarm_platform-0.2.1rc7-py3-none-any.whl
$env:SWARM_DB = Join-Path (Get-Location).Path "acceptance.sqlite3"
$env:SWARM_MAX_WORKERS = "4"
.\.venv\Scripts\python.exe -m benchmarks.launch --port 8011
```

*(Running via `python.exe -m benchmarks.launch` avoids heuristic antivirus false positives such as Avast `IDP.Generic` on unsigned `pip`-generated `swarm-host.exe` / `swarm.exe` launcher stubs. Never disable antivirus.)*

Leave Terminal 1 running. Record the **Host control token** printed there. Do **not** commit or share live tokens or join codes.

### Step 2 — Pair iPhone XR and verify readiness (Terminal 2)

1. Open `http://127.0.0.1:8011/host` in your laptop browser and enter the **Host control token**.
2. Under **Pair devices**, select your laptop's **Wi-Fi IPv4 address** (e.g. `192.168.1.34` — avoid VPN/virtual adapters such as `10.x` ProTUN or `172.x` WSL) and click **Generate pairing QR**.
3. Scan the QR with your **iPhone XR**, open in **Safari**, and tap **Join SWARM**. Keep Safari visible and the screen awake.
4. Confirm the iPhone appears under **Device Network** with automatic worker allocation (no manual tuning).
5. In Terminal 2:

```powershell
Set-Location C:\swarm-v1-test
$env:SWARM_ORIGIN = "http://127.0.0.1:8011"
$env:SWARM_HOST_TOKEN = Read-Host "Host control token"

.\.venv\Scripts\swarm.exe --token $env:SWARM_HOST_TOKEN tokens create v1-acceptance `
  --scopes resources:read jobs:write jobs:read --rate-limit 120
# Save token_id for cleanup in Step 5, and paste the printed "token" below:
$env:SWARM_TOKEN = Read-Host "Scoped API token"

.\.venv\Scripts\swarm.exe check
# Expect exit code 0 (healthy SQLite + connected Monte Carlo worker)
```

### Step 3 — Run two consecutive verified jobs + queue cancellation (Terminal 2)

```powershell
.\.venv\Scripts\python.exe -I .\lan_pilot_workflow.py `
  --origin $env:SWARM_ORIGIN `
  --size 256 `
  --jobs 2 `
  --verify spot_check `
  --demo-queue-cancel `
  --report .\rc7-lan-evidence.json
```

*Note:* With `--verify spot_check` at `256 × 256`, each job takes ~40 s while the GIL-free subprocess verifier checks sampled tiles. Keep the host console open and confirm it stays responsive.

### Step 4 — Verify phone-lock disconnection recovery (Terminal 2)

1. Open a **second browser tab on the laptop** using the local join URL (`http://127.0.0.1:8011/#join=<code>`) and tap **Join SWARM** as backup. Keep the iPhone connected too.
2. Submit a `1024 × 1024` (`4096` samples) reference job and watch it:

```powershell
$key = [guid]::NewGuid().ToString('N')
$job = .\.venv\Scripts\swarm.exe submit monte-carlo.v1 --size 1024 --iterations 4096 --idempotency-key $key | ConvertFrom-Json
.\.venv\Scripts\swarm.exe watch $job.job_id
```

3. Once the iPhone has committed tiles and has work in flight, **lock the iPhone XR for ~15 seconds**.
4. Confirm the laptop backup finishes the job cleanly, then verify the downloaded output:

```powershell
$ref1024 = "efa9e74876b026dfe5a5268217f19925e3b592e55f73426394c94173f87f15d0"
.\.venv\Scripts\swarm.exe result $job.job_id --output .\lock-test.bin --expect-sha256 $ref1024
```

5. Unlock the iPhone and return to Safari: confirm status pill shows **`Offline`** with clear instructions (**`"Sharing stopped when the page was hidden. Tap Join SWARM to reconnect."`**).

### Step 5 — Clean shutdown & evidence collection

```powershell
.\.venv\Scripts\swarm.exe --token $env:SWARM_HOST_TOKEN tokens revoke "<token_id>"
Remove-Item Env:SWARM_TOKEN,Env:SWARM_HOST_TOKEN
```

Tap **Disconnect** on the phone and laptop backup tab, then press **Ctrl+C** in Terminal 1.

---

## Pass/Fail Sign-Off Table

| # | Criterion | Pass Criteria | Result |
| --- | --- | --- | --- |
| 1 | Clean install & startup | Wheel SHA-256 matches, `swarm-host` starts cleanly with SQLite DB, `/host` opens | ☐ Pass ☐ Fail |
| 2 | iPhone XR pairing & `swarm check` | QR pairs on Wi-Fi, automatic worker allocation, `swarm check` exits `0` | ☐ Pass ☐ Fail |
| 3 | Two consecutive verified jobs + cancel | Both `reference_matched`, `same_contributor_session: true`, queued job cancelled, older result refetches identically, console stays responsive during `spot_check` | ☐ Pass ☐ Fail |
| 4 | Phone-lock disconnect & recovery | Both phone workers stop receiving work on lock, laptop completes job, `lock-test.bin` matches `$ref1024`, 0 duplicate tile rows, Safari clearly explains how to rejoin | ☐ Pass ☐ Fail |
| 5 | Clean shutdown & token revocation | Token revoked, contributors disconnected, host stops cleanly on `Ctrl+C` | ☐ Pass ☐ Fail |

## Evidence to Record (strip all tokens & join codes before sharing)
- Date, tester name, Windows version, laptop browser version, iPhone model / iOS / Safari version
- `rc7-lan-evidence.json` + Step 4 job ID, elapsed time, per-device/backend tile counts, retried tiles, and digest
- Any issue, stall, or confusing step encountered (and fix verified before declaring v1.0 complete)
