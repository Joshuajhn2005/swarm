# SWARM

**Shared Workload Acceleration through Resource Mobilization** · **Many devices. One machine.**

SWARM is a browser-based distributed-computing prototype. A host runs the
coordinator, starts an allowlisted workload and pairs consenting browser
workers over a trusted local network. Connected workers stay available
between jobs and receive compatible work automatically. They return to idle
when no compatible job is running.

The current project does not combine system RAM or transparently accelerate
arbitrary Windows applications. Work must use a kernel integrated with SWARM.

## Install the LAN beta from a wheel

On a machine with Python 3.12 or newer, install the release wheel in a
dedicated environment. Run these PowerShell commands from the folder where
you want to keep the local job database:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .\swarm_platform-0.2.0-py3-none-any.whl
$env:SWARM_DB = Join-Path (Get-Location) 'swarm.sqlite3'
.\.venv\Scripts\swarm-host.exe
```

Use the actual path to your downloaded wheel. The host command starts the
coordinator on port 8001 and opens its console. Use a trusted local network
for QR pairing. The installed `swarm` command provides the developer CLI.

To build a wheel from the source checkout, run
`python -m pip wheel --no-deps . --wheel-dir dist`. CI installs that wheel
in a fresh environment and checks both commands, coordinator health and
the browser assets from outside the checkout.

## Run the local demo

Requirements: Windows PowerShell, Python 3.12+, Node.js 22+, and the project
virtual environment with `requirements-dev.txt` installed. From this folder:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\scripts\start_swarm.ps1
```

The launcher opens the host console at <http://127.0.0.1:8001/host> and prints
the host control token and short-lived worker join code in the terminal. Use
**Pair devices** to create a QR code. Contributors scan it and press **Join
SWARM** to give consent. Keep the iPhone worker page visible while it
contributes; mobile browsers can suspend background tabs. For the two-device
demo, connect the laptop and iPhone XR to the same trusted Wi-Fi network.

Automatic calibration is the normal contributor setting. It measures a real
deterministic kernel briefly after consent, then selects one or two logical
browser workers within the current coordinator capacity. Manual counts remain
available under advanced settings. Calibration is a short CPU benchmark; it
does not measure battery health, temperature or GPU throughput.

In **Compute Studio**, set **Expected workers** to `0` to use all currently
connected workers that support the selected workload. A positive value is an
exact-count option for controlled experiments. The **512 x 512 Mandelbrot**
demo can be started from the host console; workers receive tiles automatically.
Pause, resume, cancel, results history and report export are available in the
host interface.

See [the live demo guide](docs/live-demo.md) for pairing, recovery, relay
rehearsal and benchmark instructions.

## Implemented workloads and architecture

- **Mandelbrot**: deterministic, independently reference-checked tile
  rendering.
- **Monte Carlo**: deterministic per-cell simulation with an independent
  reference result.
- **Coordinator and scheduler**: worker registration, capability matching,
  leases, bounded retries, duplicate-result rejection, pause/resume/cancel,
  single, fixed and adaptive batching.
- **Persistence**: SQLite stores job state and committed results for recovery.
- **Interfaces**: premium host console and a mobile browser worker page with
  QR pairing, explicit consent and immediate disconnect controls.
- **Relay prototype**: separate rendezvous service for private, one-use
  invitations. It is not a public deployment and cross-network operation has
  not been verified.

The running prototype is currently organized around
[`benchmarks/lan_probe.py`](benchmarks/lan_probe.py), the engine in
[`apps/coordinator/engine`](apps/coordinator/engine), the worker runtime and
kernels in [`packages`](packages), and the host interface in
[`apps/host-web/index.html`](apps/host-web/index.html). The approved
[`SWARM-Final.html`](SWARM-Final.html) is a design reference; its simulated
values are not live measurements.

## Verification

Run the full local regression suites:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
pnpm test
```

Latest local run: **76 Python tests passed, 1 skipped**;
**37 JavaScript tests passed**. The skipped Python check depends on a TLS
certificate chain that this Windows environment cannot verify. One
Starlette deprecation warning remains.

Physical laptop and iPhone XR LAN evidence, including checksums and timing
limitations, is recorded in
[`docs/research/m6-lan-demo.md`](docs/research/m6-lan-demo.md). Automated
tests and physical-device results are reported separately.

## Current limits and next work

- Mandelbrot runs on CPU. Monte Carlo matched its CPU reference in Brave on
  the RTX 3050. Controlled CPU, GPU and mixed resource trials remain pending.
- Public HTTPS/WSS relay deployment and an actual contributor on a different
  network remain unverified.
- Physical mid-job phone-disconnect recovery and controlled laptop-only vs.
  paired timing trials remain to be completed.
- Local applications can submit built-in kernels via the [job API and Python
  SDK](docs/integration-api.md). Application-specific integrations and input
  formats such as video remain future work.

The optional GPU implementation and its verification gates are tracked in
[`docs/research/webgpu-monte-carlo.md`](docs/research/webgpu-monte-carlo.md).

See [`docs/acceptance.md`](docs/acceptance.md) for verification gates,
[`docs/architecture.md`](docs/architecture.md) for the system boundaries, and
[`docs/protocol.md`](docs/protocol.md) for the worker contract.
