# M4 scheduler benchmark

Start the [LAN coordinator](m3-multi-device.md#physical-run). The PowerShell
runner uses a 1024 × 1024 image at 4096 iterations for every sample. It rotates
the mode order, validates each job and saves one JSON file per run.

```powershell
.\scripts\run_m4_lan.ps1 -Workers 1 -Repeat 5
.\scripts\run_m4_lan.ps1 -Workers 2 -Repeat 5
```

Run the first command with only the laptop joined. Then join from the iPhone
and run the second command. The server retains both connections across jobs
and resets the report and scheduler for each sample. Browser task counters
accumulate across jobs. Use the JSON for per-job counts.

## Measurements

Join normally before starting each job. On the laptop and iPhone XR, select
one worker each. Keep the pages foregrounded and use the same laptop power
setting and Wi-Fi network throughout. The runner compares these modes
with each worker count.

| Configuration | Workers | Start parameter |
| --- | --- | --- |
| Single tile | 1 or 2 | `scheduling=single` |
| Fixed batch | 1 or 2 | `scheduling=fixed` |
| Adaptive batch | 1 or 2 | `scheduling=adaptive` |

Keep the JSON from each run. Record failed runs and rerun them.
Report the number of valid samples,
median, min and max elapsed seconds, device and browser versions, and the
dispatch counts by batch size. Compare fixed and adaptive using the same two
devices. For speedup from offloading, divide the median laptop-only time by
the median combined time for the same scheduling mode.

## Scheduler

Single mode uses the original one-tile messages. Batch modes use arrays of
the same messages on the experimental LAN endpoint. Each tile retains its
own lease, attempt ID and acknowledgement. The browser computes batch tiles
sequentially on one Web Worker. It sends the results together. Fixed mode
requests up to four tiles. Adaptive starts at one and uses a smoothed estimate
of dispatch-to-commit time per tile to target roughly 40 ms per batch, capped
at four. It reduces the cap as queued work falls to leave tiles for peers.
Mandelbrot tile cost varies with position, so the target is approximate.

End-to-end time measures coordinator job start through final tile commit and
includes actual transport on a LAN run. It excludes joining and hashing.
Dispatch counts record attempted batch sizes, including any retries.

## Laptop loopback results

Five runs per mode used two warmed Node workers on the Lenovo laptop.
The workers and coordinator communicated over real loopback WebSockets.
All 15 runs committed 256 tiles and matched the M1 reference checksum.

| Mode | Median seconds | Min–max seconds | Dispatches per run |
| --- | ---: | ---: | ---: |
| Single | 2.125 | 2.000–2.156 | 256 |
| Fixed | 1.781 | 1.656–1.828 | 64 |
| Adaptive | 1.875 | 1.781–1.984 | 143–159 |

Fixed batching had the lowest median on this laptop. Both workers ran on
the same CPU over loopback. The repeated laptop and iPhone comparison is
still pending.

```powershell
.\.venv\Scripts\python.exe -m benchmarks.loopback_scheduler --repeat 5 --workers 2 --output m4-loopback.json
```

Individual timings, tile counts and dispatch histograms are in
[m4-loopback-results.json](../../benchmarks/m4-loopback-results.json).

The automated tests exercise both modes with the real Node kernel and
in-process WebSocket messages. The browser script test verifies that the
worker sends one result batch and advances after its acknowledgements.
The PowerShell runner also completed one round across all three modes over
loopback with one persistent Node worker and produced three validated reports.
