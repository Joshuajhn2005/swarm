# Laptop and iPhone XR LAN demo

SWARM stands for Shared Workload Acceleration through Resource Mobilization.
On 14 December 2026, the laptop and iPhone XR completed one Mandelbrot job
on the same Wi-Fi network. The completion screenshot and the SQLite report
agree on the tile counts and reference verification.

| Measurement | Result |
| --- | --- |
| Job ID | `35ccf08c5cc24a5cb1fe56ad51adf05e` |
| Workload | Mandelbrot, 512 × 512, 1024 iterations |
| Scheduling | Single tile |
| Tiles committed | 64 of 64 |
| Laptop | 43 tiles, 176,128 pixels |
| iPhone XR, listed as LAN peer 1 | 21 tiles, 86,016 pixels |
| Elapsed time | 2.500 seconds |
| Throughput | 104,858 committed pixels per second |
| Reference SHA-256 | `1c1f0a586762445472b3e91829b50981a33b015dd51aba10393bb95b189fde0a` |
| Verification | Reference checksum matched |

The archived report contains one timed run at these settings. For a
comparable baseline, run the same Compute Studio preset with only the
laptop worker connected and change Expected workers to 1. Repeat both
setups under the same conditions and compare median elapsed times. Report
speedup as laptop-only median divided by two-device median.

The physical disconnect recovery check is a separate run. Use a larger
job, confirm the phone has committed work, disconnect it while the job is
active and confirm the laptop completes the job with a matching checksum.

## Automatic resource pool follow-up

On 14 December 2026, two consecutive 512 x 512 Mandelbrot jobs were run from
the host console while the laptop and iPhone XR remained connected. Both
screenshots show all 64 tiles completed and the reference checksum matched.
The console identified the phone as `LAN peer 1` and showed four connected
logical workers across the laptop and phone sessions.

| Run | Laptop tiles | LAN peer tiles | Elapsed | Throughput |
| --- | ---: | ---: | ---: | ---: |
| 1 | 56 | 8 | 2.469 s | 106,174 committed pixels/s |
| 2 | 49 | 15 | 1.890 s | 138,701 committed pixels/s |

These runs verify that both participants contributed on successive jobs
without reconnecting and that outputs passed the reference check. They are
not a controlled speedup comparison: there are only two trials, and the
distribution of tiles differed. A laptop-only baseline, repeated paired
trials and a physical mid-job disconnect recovery check remain outstanding.
