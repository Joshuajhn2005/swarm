# SWARM live demo and morning verification

SWARM stands for Shared Workload Acceleration through Resource Mobilization.
The Lenovo laptop hosts the coordinator and contributes through its browser.
The iPhone XR contributes through Safari.

## Start the coordinator

Use a trusted private Wi-Fi network and connect both devices to it. Stop any
older coordinator using port 8001. From the project directory, run:

```powershell
.\scripts\start_swarm.ps1
```

This uses `swarm.sqlite3` for recovery. The terminal prints a fresh host control
token and worker join code. Keep the host token on the laptop. If the QR
dependency is missing, install the project's updated requirements in the venv
before the run. A pairing link is also available in the host console.

The launcher opens the laptop's default browser and signs in automatically.
Its single-use link expires after 60 seconds. The console removes the launch
code from the address bar before exchanging it for the in-memory host token.
Keep the launch link private. Refreshing the page or locking the console
requires the terminal token to sign in again.

For manual startup, add `-NoBrowser` to the command above. If automatic sign-in
fails, open [the host console](http://127.0.0.1:8001/host) and enter the host
control token printed in the terminal.

Open **Pair devices**. Confirm the suggested Wi-Fi IPv4
address or select the correct one if several adapters appear. Use **Refresh
addresses** after changing networks. If detection fails, enter the Wi-Fi IPv4
address from ipconfig. Generate the pairing QR and scan it on the iPhone.
Safari should prefill the worker join code. When the countdown expires or
another console rotates the code, generate a fresh QR for new joins.
Tap **Join SWARM** to consent. On the laptop, open the worker page from the
console and join. Automatic calibration is the default and is bounded to
one or two workers according to measured throughput and current coordinator
capacity. The demo preset uses all compatible connected workers by setting
Expected workers to **0**. For an exact-count experiment, choose **1 worker**
under **Advanced contribution settings** on each device and set the exact
connected worker count in Compute Studio.
The laptop worker at `127.0.0.1` stays
connected when you switch to the host console. Safari should stay visible on
the iPhone. A LAN worker disconnects when its page becomes hidden.

## Read the host dashboard

Use **Pair devices** for the QR code and **Compute Studio** to start a job.
Leave Expected workers at 0 to schedule onto the available compatible pool,
including across consecutive jobs while participants remain connected.
**Device Network** lists logical workers grouped by privacy-preserving
participant session IDs. A reconnect can create another row for the same
physical device. Check the current status and committed tile count alongside
the short worker ID.

**Dashboard** shows the job average above a chart of the last 60 measured
intervals. The console requests status every 700 ms. The chart divides newly
committed work by the elapsed time between snapshots. Monte Carlo counts each
sample within a cell, while Mandelbrot counts pixels. A fast job can finish
between polls, leaving only the average. A restored job omits timing because
the original clock is unavailable.

If status fails or the coordinator rejects the token, the console clears the
chart, worker table and pairing QR, disables job controls and stops polling.
Reconnect with the current host token. Check **Live Execution** before starting
another run because losing the console connection does not cancel a job.

## Benchmark Lab and Results History

Restart an older coordinator before using the lab. Finish any active run and
save its report first. Stop the coordinator with Ctrl+C, launch the script
above, then refresh the host page and reconnect with the new tokens.

1. Join one laptop worker at 127.0.0.1. In **Benchmark Lab**, select **Laptop
   only** and run one round for a smoke test or five rounds for measurements.
2. Join the iPhone XR on the same Wi-Fi and keep Safari visible. Choose
   **Laptop + phone** and repeat with one worker on each device. SWARM uses
   local and remote connections to classify the setup. It cannot identify a
   specific phone model.
3. Leave the host tab open. Each round runs single, fixed and adaptive
   scheduling in rotating order. **Stop after current job** prevents the next
   launch. To interrupt an active job use **Cancel** in Live Execution.
4. Check **Results History** for individual reports or export the latest 100
   as JSON. SQLite keeps completed reports across restarts. Without SWARM_DB
   the server retains only its most recent 100 completions in memory. Earlier
   jobs without archived reports and cancelled jobs are absent.

The table uses up to five newest eligible runs per scheduler and setup from
these 100 reports, including matching Compute Studio runs across sessions.
It shows the median, count and range. Use the same devices and power settings.
Only verified 256-tile Mandelbrot runs at 1024 × 1024 and 4096 iterations
qualify. Pauses, recovery, changed workers, missing contributions and invalid
timings exclude a run. A timeout stops the series without cancelling the job.
The lab cannot control background activity or ensure identical hardware
between sessions. Keep the JSON for a controlled comparison.

## Interactive checks

| Check | Expected result |
| --- | --- |
| Pair the iPhone with its camera | Safari opens the worker page with the code filled in, and no work starts before Join |
| Start Mandelbrot with Expected workers 0 | Connected compatible workers can receive tiles, progress reaches 100%, and the reference checksum matches at 512 × 512 and 1024 iterations |
| Show fractal | The host displays the assembled image |
| Pause during a large job | Workers finish the tiles already assigned, then wait. Resume allows new assignments |
| Cancel during a large job | The job becomes cancelled, worker connections close, and progress stops. Join again before starting another job |
| Run Monte Carlo at 64 × 64 and 64 samples per cell | The estimate is about 3.141251 and the reference checksum matches. Each cell has a deterministic stream |
| Restart partway through a larger job | Open the console with its new host token and reconnect workers using the new join code. Previously committed tiles remain, and the same job finishes from its saved progress |
| Save report and sound | The JSON contains real totals and timing. The completion tone plays only if enabled |

For restart testing, use a larger workload and pause after some tiles commit
to hold the job open before stopping the coordinator. After restart it resumes
when a capable worker joins. Recovery preserves results and retry counts.
Connections and pause state are reset. Recovered jobs omit end-to-end timing
because the original monotonic start time belongs to the previous process.

## Performance measurements

Use the [M4 benchmark procedure](research/m4-scheduler-benchmark.md) with only
the laptop first, then with both devices. Use the same database configuration
for every sample in a comparison. The existing M4 loopback timing used the
in-memory coordinator. SQLite adds synchronous writes to the live demo, and
those writes are included in its timing.

The approved `SWARM-Final.html` remains the separate simulated design
reference. The live dashboard is at `/host`.

## Activity and preferences

Activity Log records up to 200 changes observed during the current console
connection. Export before locking or refreshing the page. It shows short
worker IDs, connection changes, job transitions and checksum results.
The log omits pairing links and credentials. Short-lived events between
status requests may be missed.

Settings saves only the refresh interval and default scheduler in browser
storage. Audio is opt-in per tab. Lock console clears the local connection
and stops queuing further jobs in that tab. It does not revoke the host
token, invalidate an issued join code or disconnect workers.

## Remote invitation prototype

This feature is off by default. The existing LAN QR still works independently.
One outbound WebSocket connects the coordinator to a trusted relay. The relay
serves the worker page and the two compute kernels. It has no host console or
benchmark routes. The relay sees the joined worker's code, inputs and results.
Use only trusted participants and non-sensitive workloads. A reference match
checks the final result. Individual remote results are not independently verified.

### Local rehearsal

In two PowerShell windows at the repository root, set SWARM_RELAY_ORIGIN to
http://127.0.0.1:8090 and SWARM_RELAY_KEY to the same private random value of
at least 32 characters. Keep this key separate from host and worker tokens.
In the first window run the relay with one process.

```powershell
.\.venv\Scripts\python.exe -m uvicorn benchmarks.relay:app --host 127.0.0.1 --port 8090 --ws-max-size 1048576
```

In the second window launch an isolated coordinator with its own database.

```powershell
.\scripts\start_swarm.ps1 -Port 8012 -Database relay-demo.sqlite3
```

Open http://127.0.0.1:8012/host and connect. Under Pair devices choose Create
private link. Open it in another browser window, keep that window visible and
join with one worker. Start a 64 × 64 Monte Carlo job with 64 samples per cell
in Compute Studio. Check the checksum and internet-1 contribution. Add a
laptop worker and select two expected workers to try hybrid scheduling.
Benchmark Lab remains limited to the laptop and LAN comparison.

A link accepts one join within 15 minutes. Closing the host tab or locking
the console does not revoke it. Use Revoke link and disconnect to stop the
bridge. After a disconnect, create a new link. Keep the link private.

### Before a cross-network trial

The loopback URL works only on the same computer. A trusted, separately
hosted relay needs an HTTPS origin with WebSocket upgrades, a single relay
process, bounded connection rates and timeouts suitable for idle invitations.
Set the exact same HTTPS origin without a trailing slash on both services.
Keep the coordinator private. Only the relay should be internet-facing.
The prototype has no end-to-end encryption or protection against a malicious
relay. Deployment, load testing and physical cross-network verification remain pending.

## Hybrid recovery evidence

The automated test `test_hybrid_disconnect_reassigns_unfinished_tile` uses
a loopback WebSocket relay and a local worker. For a 512 × 512 Mandelbrot
job at 1024 iterations, the relay worker commits one tile and leaves with
one outstanding. The local worker commits 63 tiles, including the reassigned
tile with a new attempt ID. The test checks the archived reference checksum,
262,144 committed pixels and both contributor flags. This verifies protocol
recovery on one computer. It does not measure international latency or speedup.

The Pair devices countdown applies only to joining. It disappears on connection.
The dashboard counts completed cells separately for laptop, LAN, internet relay
and restored work, including cells committed before disconnection.

See the [relay deployment guide](../deploy/relay/README.md) for the container and release checks.

## Adaptive scheduling for internet workers

Choose Adaptive batch in Compute Studio. Device Network shows the most
recent dispatch size and, for relay workers, smoothed compute time per tile
and overhead per batch. Overhead is dispatch-to-commit time minus reported
computation. It includes serialization, queueing and storage as well as the
network. These estimates are advisory and rely on worker-reported timing.

The first dispatch is one tile. Each committed batch contributes 30% to the
next timing estimate. The target compute budget follows overhead between
40 and 160 ms, capped at four tiles per dispatch. With multiple workers,
the relay receives one tile at a time once pending tiles fall to four per
connected worker or fewer. Invalid timing falls back to the LAN estimator.

A deterministic single-worker model with 256 tiles, 10 ms compute per tile
and 110 ms overhead per batch required 65 dispatches versus 256 under the
earlier estimator. This is a simulation. Measure actual elapsed time and
verify the checksum before claiming speedup on a real network.

## Automatic resource allocation

Automatic is the default for contributors. After Join, the browser warms up
temporary Web Workers on a fixed 64 × 64 Mandelbrot tile and measures aggregate
cells per second. Each candidate gets at least 120 ms of measured work within
a 2.4-second calibration deadline. SWARM selects two only if the second worker
improves aggregate throughput by at least 25%. The relay uses one worker per
invitation. If timing fails, SWARM falls back to one. Cancel calibration
terminates the temporary workers. Hiding the page cancels calibration.

LAN calibration checks the coordinator's available slots. This is a snapshot.
Concurrent joins can fill slots before admission. The coordinator still
enforces four active worker connections across all contributors. A random
nonce groups sockets from the same browser join for display. The coordinator
keeps that grouping across jobs. The identifier represents a participant
session and does not identify a physical device across tabs or reconnects.

Compute Studio defaults to 0 expected workers, which uses the compatible
workers currently available. A positive count still requires an exact match
for controlled benchmarks. Advanced contribution settings provides manual
counts. Restart the coordinator between runs to load the updated hello schema.
The participant nonce is an optional hello field. Existing clients can omit it.

One local Node worker-thread calibration measured 633,624 cells/s with one
worker and 1,222,955 with two. This is a short CPU measurement on a fixed tile.
It does not measure distributed speedup. Safari calibration, sustained
resource limits and post-join worker-count adjustment remain to be verified
or implemented. Browser API availability is detected separately from measured
performance. GPU execution and battery-aware allocation are still pending.
