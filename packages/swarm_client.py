"""Standard library Python SDK (sync & async) for SWARM's commercial v1 API."""

import asyncio
import base64
from contextlib import closing
from http.client import HTTPConnection, HTTPSConnection, IncompleteRead
import json
import os
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from uuid import UUID


class SwarmError(RuntimeError):
    """Base exception for SWARM SDK errors."""


class SwarmJob(dict):
    """Dictionary-compatible job handle returned by SwarmClient.submit()."""

    def __init__(self, client: "SwarmClient", data: dict):
        super().__init__(data)
        self._client = client

    @property
    def job_id(self) -> str:
        return self["job_id"]

    def status(self) -> dict:
        return self._client.status(self.job_id)

    def wait(self, *, timeout: float = 120.0, interval: float = 0.25) -> dict:
        return self._client.wait(self.job_id, timeout=timeout, interval=interval)

    def result(self) -> bytes:
        return self._client.result(self.job_id)

    def cancel(self) -> dict:
        return self._client.cancel(self.job_id)

    def pause(self) -> dict:
        return self._client.pause(self.job_id)

    def resume(self) -> dict:
        return self._client.resume(self.job_id)

    def events(self, *, reconnect_attempts: int = 3):
        return self._client.events(self.job_id, reconnect_attempts=reconnect_attempts)


class SwarmClient:
    """Synchronous client for SWARM's versioned developer API."""

    def __init__(
        self,
        host_token: str | None = None,
        origin: str | None = None,
        *,
        timeout: float = 15.0,
        allow_remote_https: bool = False,
    ):
        token = host_token if host_token is not None else (
            os.environ.get("SWARM_TOKEN") or os.environ.get("SWARM_HOST_TOKEN") or ""
        )
        if not token:
            raise ValueError("A host or scoped API token is required (pass host_token or set SWARM_TOKEN)")
        resolved_origin = origin or os.environ.get("SWARM_ORIGIN") or "http://127.0.0.1:8001"
        parsed = urlsplit(resolved_origin)
        is_loopback = parsed.hostname in {"127.0.0.1", "::1", "localhost"}
        valid_scheme = (
            (parsed.scheme == "http" and is_loopback)
            or (parsed.scheme == "https" and (is_loopback or allow_remote_https))
        )
        if (
            not valid_scheme
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("SWARM client requires a loopback HTTP origin or explicit HTTPS origin")
        self._origin = resolved_origin.rstrip("/")
        self._scheme = parsed.scheme
        self._host = parsed.hostname
        self._port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self._token = token
        self._timeout = float(timeout)

    def _connect(self):
        cls = HTTPSConnection if self._scheme == "https" else HTTPConnection
        return cls(self._host, self._port, timeout=self._timeout)

    def _request(
        self, path: str, *, method: str = "GET", payload=None, binary: bool = False,
        idempotency_key: str | None = None,
    ):
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"X-Host-Token": self._token}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        connection = self._connect()
        try:
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                detail = response.read(4096).decode("utf-8", errors="replace")
                raise HTTPError(self._origin + path, response.status, detail, response.headers, None)
            return response.read() if binary else json.load(response)
        finally:
            connection.close()

    def health(self) -> dict:
        return self._request("/api/v1/health")

    def resources(self) -> dict:
        return self._request("/api/v1/resources")

    def kernels(self) -> dict:
        return self._request("/api/v1/kernels")

    def jobs(self, *, status: str | None = None, limit: int = 100) -> dict:
        params = {"limit": limit}
        if status is not None:
            params["status"] = status
        return self._request("/api/v1/jobs?" + urlencode(params))

    def submit(
        self,
        kernel: str,
        *,
        input_data: dict | None = None,
        size: int = 512,
        iterations: int = 1024,
        scheduling: str = "adaptive",
        backend: str | None = None,
        backend_policy: str = "auto",
        priority: int = 50,
        deadline_ms: int | None = None,
        verify: str = "none",
        idempotency_key: str | None = None,
    ) -> SwarmJob:
        """Submit once. To retry a lost response, reuse the key and the same settings."""
        policy = backend if backend is not None else backend_policy
        payload: dict = {
            "kernel": kernel,
            "scheduling": scheduling,
            "priority": priority,
            "verify": verify,
        }
        if input_data is not None:
            payload["input"] = input_data
        else:
            payload["size"] = size
            payload["iterations"] = iterations
        if policy != "auto":
            payload["backend_policy"] = policy
        if deadline_ms is not None:
            payload["deadline_ms"] = deadline_ms
        # Older coordinators reject this path instead of ignoring the header.
        path = "/api/v1/jobs" if idempotency_key is None else "/api/v1/jobs/idempotent"
        data = self._request(path, method="POST", payload=payload, idempotency_key=idempotency_key)
        return SwarmJob(self, data)

    def submit_convolution(
        self,
        width: int,
        height: int,
        pixels: bytes,
        *,
        channels: int = 1,
        preset: str | None = None,
        kernel_size: int = 3,
        weights: list[int] | None = None,
        divisor: int = 1,
        bias: int = 0,
        scheduling: str = "adaptive",
        backend: str = "auto",
        priority: int = 50,
        verify: str = "none",
        idempotency_key: str | None = None,
    ) -> SwarmJob:
        input_data: dict = {
            "image_width": width,
            "image_height": height,
            "channels": channels,
            "pixels_b64": base64.b64encode(pixels).decode("ascii"),
        }
        if preset is not None:
            input_data["preset"] = preset
        else:
            input_data["kernel_size"] = kernel_size
            input_data["weights"] = list(weights or [])
            input_data["divisor"] = divisor
            input_data["bias"] = bias
        return self.submit(
            "convolution.v1",
            input_data=input_data,
            scheduling=scheduling,
            backend=backend,
            priority=priority,
            verify=verify,
            idempotency_key=idempotency_key,
        )

    def status(self, job_id: str) -> dict:
        return self._request("/api/v1/jobs/" + UUID(job_id).hex)

    def wait(self, job_id: str, *, timeout: float = 120.0, interval: float = 0.25) -> dict:
        if timeout <= 0 or interval <= 0:
            raise ValueError("Timeout and polling interval must be positive")
        deadline = time.monotonic() + timeout
        while True:
            state = self.status(job_id)
            if state["job"]["status"] in {"completed", "failed", "cancelled"}:
                return state
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("SWARM job did not finish before the deadline")
            time.sleep(min(interval, remaining))

    def result(self, job_id: str) -> bytes:
        """Return the completed output bytes (uint16-le for grids, uint8 for convolution)."""
        return self._request("/api/v1/jobs/" + UUID(job_id).hex + "/result", binary=True)

    def cancel(self, job_id: str) -> dict:
        return self._request("/api/v1/jobs/" + UUID(job_id).hex + "/cancel", method="POST")

    def pause(self, job_id: str) -> dict:
        return self._request("/api/v1/jobs/" + UUID(job_id).hex + "/pause", method="POST")

    def resume(self, job_id: str) -> dict:
        return self._request("/api/v1/jobs/" + UUID(job_id).hex + "/resume", method="POST")

    def events(self, job_id: str, *, reconnect_attempts: int = 3):
        """Yield live snapshots, resuming from the current state after a connection loss."""
        if type(reconnect_attempts) is not int or not 0 <= reconnect_attempts <= 10:
            raise ValueError("Reconnect attempts must be an integer from 0 to 10")
        path = "/api/v1/jobs/" + UUID(job_id).hex + "/events"
        previous = None
        for attempt in range(reconnect_attempts + 1):
            failure = None
            try:
                with closing(self._event_stream(path)) as snapshots:
                    for snapshot in snapshots:
                        state = {key: value for key, value in snapshot.items() if key != "elapsed_ms"}
                        if state != previous:
                            previous = state
                            yield snapshot
                        if snapshot["status"] in {"completed", "failed", "cancelled"}:
                            return
            except HTTPError as exc:
                if exc.code not in {502, 503, 504}:
                    raise
                failure = exc
            except (ConnectionError, TimeoutError, IncompleteRead) as exc:
                failure = exc
            if attempt == reconnect_attempts:
                raise SwarmError("SWARM event stream ended before the job reached a terminal state") from failure
            time.sleep(min(0.25 * 2 ** attempt, 2.0))

    def _event_stream(self, path: str):
        connection = self._connect()
        try:
            connection.request("GET", path, headers={"X-Host-Token": self._token, "Accept": "text/event-stream"})
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                detail = response.read(4096).decode("utf-8", errors="replace")
                raise HTTPError(self._origin + path, response.status, detail, response.headers, None)
            while True:
                raw_line = response.readline()
                if not raw_line.endswith(b"\n"):
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if line.startswith("data: "):
                    snapshot = json.loads(line[6:])
                    if response.chunked and snapshot["status"] in {"completed", "failed", "cancelled"}:
                        # The coordinator ends the HTTP body after the terminal frame.
                        # Consume the separator and end marker before the caller closes.
                        try:
                            if response.readline(2) in {b"\n", b"\r\n"}:
                                response.read(1)
                        except (ConnectionError, TimeoutError, IncompleteRead):
                            # The terminal snapshot has already arrived.
                            pass
                    yield snapshot
        finally:
            connection.close()

    def create_token(
        self,
        name: str,
        *,
        scopes: list[str] = ("jobs:read", "jobs:write", "resources:read"),
        rate_limit_per_min: int = 120,
    ) -> dict:
        return self._request(
            "/api/v1/tokens",
            method="POST",
            payload={
                "name": name,
                "scopes": list(scopes),
                "rate_limit_per_min": rate_limit_per_min,
            },
        )

    def list_tokens(self) -> dict:
        return self._request("/api/v1/tokens")

    def revoke_token(self, token_id: str) -> dict:
        return self._request("/api/v1/tokens/" + token_id, method="DELETE")

    def diagnostics(self) -> dict:
        return self._request("/api/v1/diagnostics")


class AsyncSwarmClient:
    """Async wrapper over SwarmClient for asyncio applications."""

    def __init__(self, *args, **kwargs):
        self._sync = SwarmClient(*args, **kwargs)

    async def health(self) -> dict:
        return await asyncio.to_thread(self._sync.health)

    async def resources(self) -> dict:
        return await asyncio.to_thread(self._sync.resources)

    async def kernels(self) -> dict:
        return await asyncio.to_thread(self._sync.kernels)

    async def jobs(self, **kwargs) -> dict:
        return await asyncio.to_thread(self._sync.jobs, **kwargs)

    async def submit(self, *args, **kwargs) -> SwarmJob:
        return await asyncio.to_thread(self._sync.submit, *args, **kwargs)

    async def status(self, job_id: str) -> dict:
        return await asyncio.to_thread(self._sync.status, job_id)

    async def wait(self, job_id: str, **kwargs) -> dict:
        return await asyncio.to_thread(self._sync.wait, job_id, **kwargs)

    async def result(self, job_id: str) -> bytes:
        return await asyncio.to_thread(self._sync.result, job_id)

    async def cancel(self, job_id: str) -> dict:
        return await asyncio.to_thread(self._sync.cancel, job_id)
