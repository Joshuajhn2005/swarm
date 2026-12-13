# SWARM M2 - Cross-Device Computational Offloading

## Experiment
A Windows laptop hosted the SWARM coordinator.
An iPhone connected through Safari over local Wi-Fi.

## Configuration
- Workload: Mandelbrot rendering
- Resolution: 512 x 512
- Maximum iterations: 1024
- Total tasks: 64
- Communication: WebSocket
- Execution: Browser CPU Web Worker

## Results
- Completed tasks: 64/64
- Computed pixels: 262144
- Reported worker throughput: 59051.60 pixels/sec
- Additional smartphone software: None

## Output SHA-256
1c1f0a586762445472b3e91829b50981a33b015dd51aba10393bb95b189fde0a

The checksum matches the previous local CPU benchmark.

## Automated integration tests
- Invalid join token: Passed
- Remote computation: Passed
- Disconnected worker recovery: Passed

## Limitations
- Experimental trusted-LAN harness.
- Unencrypted HTTP and WebSocket communication.
- The iPhone executed all computational tasks.
- Reported throughput is not end-to-end network throughput.
- Combined laptop and smartphone speedup is not yet measured.
- GPU acceleration was not used.
