# M7 deterministic Monte Carlo workload

Each grid cell starts a reproducible xorshift32 stream derived from its
global cell index. Two 16-bit coordinates define a uniform sample in a
unit square. The kernel counts samples inside a quarter circle. The
coordinator computes π as four times total hits divided by total samples.
A cell's stream is independent of tile size, batch size and worker order.
The fixed seed supports reproducibility and has no security use.

An independent Python reference for a 64 × 64 grid and 64 samples per
cell produced 205,865 hits in 262,144 samples. The estimate was
3.1412506103515625 and the little-endian result SHA-256 was
`25e54141dc89906c82c1c004b8bbebd31029836104410001b657d6f284be809b`.
The JavaScript kernel reproduces that digest.

## Laptop loopback measurements

Two Node workers on the Lenovo laptop shared a 256 × 256 job at 1024
samples per cell. Three runs per mode used real loopback WebSockets with
in-memory coordination. Every run evaluated 67,108,864 samples, returned
the same cell counts and estimated π as 3.1419270038604736.

| Mode | Median seconds | Min–max seconds |
| --- | ---: | ---: |
| Single tile | 0.328 | 0.313–0.343 |
| Fixed batch | 0.297 | 0.296–0.312 |
| Adaptive batch | 0.329 | 0.328–0.343 |

The common SHA-256 is
`536bab12c9aea79a8f1b16f920027235b065a81e77d7638f9f7a5338c072b058`.
See [the raw timings](../../benchmarks/m7-loopback-results.json). This workload
has only 16 tiles, so scheduler startup and timer resolution influence the
short timings. The browser and iPhone XR results are pending.

```powershell
.\.venv\Scripts\python.exe -m benchmarks.loopback_scheduler --kernel monte-carlo.v1 --size 256 --iterations 1024 --repeat 3 --output m7-loopback.json
```
