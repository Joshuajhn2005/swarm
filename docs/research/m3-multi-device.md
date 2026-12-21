# M3 Mandelbrot check with one laptop and one iPhone XR

The Windows laptop runs the coordinator and a browser worker. The iPhone XR
runs a Safari worker. Use one logical worker per device for M3. The coordinator
supports up to four slots, but extra slots on either device still count toward
the same two physical devices.

## Physical run

Use a trusted private Wi-Fi network. Traffic is unencrypted. Run one coordinator
process from the repository root in PowerShell.

```powershell
.\.venv\Scripts\python.exe -m uvicorn benchmarks.lan_probe:app --host 0.0.0.0 --port 8001 --no-proxy-headers
```

Keep the host control token on the laptop. Use only the join code in the browsers.

1. On the laptop, run `ipconfig` and find the Wi-Fi adapter's IPv4 address.
2. On the iPhone XR, open `http://HOST-LAN-IP:8001/` in Safari using that address. Enter the join code, select one worker and join. Keep Safari open and the screen awake.
3. On the laptop, refresh http://127.0.0.1:8001/ and enter the join code. Select one worker and click **Join after the first tile**. Keep the waiting page visible beside PowerShell. Only the iPhone should be connected at this point.
4. Run the block below in a second PowerShell window on the laptop. The laptop browser automatically connects after the first committed tile. Leave both pages open until the job finishes.

```powershell
$base = 'http://127.0.0.1:8001/benchmark'
$secret = Read-Host 'Host control token' -AsSecureString
$headers = @{'x-host-token' = [System.Net.NetworkCredential]::new('', $secret).Password}
try {
    $job = Invoke-RestMethod -Method Post -Uri "$base/start?size=1024&iterations=4096&expected_workers=1" -Headers $headers -ErrorAction Stop
    $deadline = (Get-Date).AddMinutes(2)
    do {
        Start-Sleep -Milliseconds 250
        $state = Invoke-RestMethod -Uri "$base/status" -Headers $headers -ErrorAction Stop
        Write-Host "$($state.job.committed_tasks) / $($state.job.total_tasks) tiles"
    } while ($state.job.status -in 'queued','running' -and (Get-Date) -lt $deadline)
    $state.report
    $state.workers | Format-Table peer,committed_at_join,completed_tasks,committed_pixels
    $state | ConvertTo-Json -Depth 8 | Out-File "m3-$($job.job_id).json" -Encoding utf8
} finally {
    Remove-Variable headers,secret
}
```

If the job is still running at timeout, the file is a partial snapshot.
Restart the server for each new run and use the new codes. For a laptop-only
comparison, connect only the laptop browser before starting the same block.
Leave the iPhone disconnected for that entire run.

## Reading the evidence

Require completed status, 256 committed tiles, 1,048,576 pixels and
`matches_reference` true. For the two-device run, verify all of the following
in the saved JSON.

- `host_contributed` and `late_contributor` are true.
- `remote_contributing_addresses` equals 1.
- Both `remote-1` (iPhone XR) and `host` (laptop) have positive `completed_tasks`.
- The laptop's `committed_at_join` is at least 1. If it joined too early or missed all remaining work, repeat the run.

Record the device models and browsers alongside the JSON. Address labels alone
cannot establish physical identity. The deliberate delay affects timing, so
use this run to verify dynamic joining and correctness only.

Combined pixels per second uses committed pixels divided by time from host
start to final commit. It includes transport and excludes checksum generation.
Worker rates are smoothed per-tile estimates and should not be summed.
The report compares the completed image against one-worker reference hashes
for 1024 × 1024 at 4096 iterations and 512 × 512 at 1024 iterations.
A null comparison means incomplete or no matching reference configuration.

## Physical runs on 13 December 2026

**M3 passed.** In job `db4b744d055a4745932c3a2a495e86dd`, the iPhone XR
started alone. The laptop joined after 11 tiles had committed. The coordinator
recorded 256 of 256 tiles in 3.672 seconds, or 285,560 committed pixels per second.

| Worker | Committed tiles | Committed pixels | Tile share |
| --- | ---: | ---: | ---: |
| Windows laptop | 212 | 868,352 | 82.81% |
| iPhone XR | 44 | 180,224 | 17.19% |
| Total | 256 | 1,048,576 | 100% |

The 1024 × 1024 image at 4096 iterations matched the [M1 host-only reference](m1-local-benchmark.md).
Its SHA-256 was `4b6465dfff25432cc821010096067902c5084da44d595866f8acb643ee59d52c`.
The run verifies dynamic joining and correctness. Measuring the effect of
adding the phone requires repeated laptop-only and combined browser runs.

### Earlier phone-only run

The iPhone XR committed all 256 tiles in 21.828 seconds at 48,038 pixels per
second. The SHA-256 matched the 1024 × 1024 reference at 4096 iterations.
The laptop worker was disconnected at completion and committed zero tiles.
This establishes phone-only correctness.

## Automated evidence

`tests/engine/test_lan_probe.py` runs four Node workers through in-process
WebSockets with synthetic addresses. Three join after the first tile.
All 256 tiles reproduce the [M1 checksum](m1-local-benchmark.md).
The test controls submission order to check accounting. Its timing cannot
establish LAN speedup.
