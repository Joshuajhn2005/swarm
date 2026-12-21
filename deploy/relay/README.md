# SWARM relay deployment

This package runs one invitation relay on a separate server. Keep the laptop
coordinator private. The relay receives worker code, invitations, tasks and
results in readable form. Use trusted operators and non-sensitive workloads.

## Check the package locally

From the repository root, use Python with the relay requirements installed.
Run `python scripts/check_relay.py` to stage the Dockerfile COPY inputs in
a temporary directory and run the relay on an ephemeral loopback port.
Run `python scripts/check_relay.py --docker` with Docker running and port
8090 free to build and test the Compose service. The second command creates
a separate Compose project and removes its containers after the check.

Both checks generate temporary credentials, fetch the browser assets,
check that coordinator routes return 404 and exchange WebSocket messages
over loopback. They do not test a public HTTPS proxy or external connectivity.

## Server preparation

Use a Linux host with Docker Compose and an HTTPS reverse proxy running on
the host. Reserve a dedicated hostname. Set these environment variables in
the deployment environment and on the laptop before starting the coordinator.

- SWARM_RELAY_ORIGIN is the exact lowercase HTTPS origin, for example
  https://relay.example.org without a trailing slash.
- SWARM_RELAY_KEY is a private random value shared only by the relay and
  coordinator. Generate it once with Python secrets.token_hex(32). Keep it
  outside the repository. Never send it in an invitation or paste it in chat.

From the repository root on the relay host run:

```sh
docker compose -f deploy/relay/compose.yaml config --quiet
docker compose -f deploy/relay/compose.yaml up -d --build
docker compose -f deploy/relay/compose.yaml ps
curl --fail http://127.0.0.1:8090/healthz
```

Only the relay process belongs on this server. Compose binds its port to
host loopback. The Docker build allowlist excludes the SQLite database,
coordinator, reports and local credentials. The process runs without root
permissions and with a read-only filesystem.

## HTTPS proxy

Route the dedicated hostname to 127.0.0.1 port 8090. Terminate TLS at the
proxy, preserve Origin and Authorization and support WebSocket upgrades for
/bridge and /ws/worker. Allow idle invitations for 15 minutes plus a margin.
Limit handshake request rates and avoid logging credentials or frames.
Use one replica and one process because pairing state lives in memory.
Capacity is 32 coordinator connections and 64 worker connections, including
pending handshakes. The health endpoint checks process responsiveness only.

## Release checks

1. Check that the public HTTPS health endpoint returns HTTP 200 and that
   /host and /benchmark/status return 404 on the relay.
2. In the laptop console create a private link under Pair devices. Use a phone
   on mobile data. Join with one worker and check the internet-1 label.
3. Run the 64 × 64 Monte Carlo workload at 64 samples per cell. Require a
   matching reference. Revoke the link and confirm the worker disconnects.
4. Repeat with a laptop worker and a remote worker using a larger job.
   Save the report and confirm both contributed. Check recovery by disconnecting
   the remote worker mid-job.

To stop the relay use docker compose -f deploy/relay/compose.yaml down.
This disconnects all relay workers. To rotate the key, replace it on both
sides and recreate the relay and restart the coordinator between jobs.
