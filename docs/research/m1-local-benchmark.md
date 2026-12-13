# SWARM M1 - Local CPU Benchmark

## Objective
Evaluate parallel computational performance using the SWARM engine.

## Experimental configuration
- Workload: Mandelbrot rendering
- Resolution: 1024 x 1024
- Maximum iterations: 4096
- Tile size: 64 x 64
- Total tasks: 256
- Repetitions per configuration: 5
- Total experiments: 20

## Results

| Workers | Median seconds | Speedup |
|---------|----------------|---------|
| 1       | 2.328          | 1.00x   |
| 2       | 1.250          | 1.86x   |
| 4       | 0.718          | 3.24x   |
| 8       | 0.453          | 5.14x   |

## Correctness

All 20 experiments produced identical output checksums.

SHA-256:
4b6465dfff25432cc821010096067902c5084da44d595866f8acb643ee59d52c

## Limitations
- All workers ran on a single physical laptop.
- No network communication or GPU acceleration.
- Process startup and warmup were excluded.
- Cross-device acceleration is not yet verified.

## Conclusion
SWARM achieved a measured 5.14x speedup using eight local CPU workers.
