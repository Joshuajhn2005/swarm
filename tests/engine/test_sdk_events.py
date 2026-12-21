from contextlib import closing, contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from threading import Thread
from urllib.error import HTTPError

import pytest

from packages.swarm_client import SwarmClient, SwarmError
from packages.swarm_cli import main


JOB_ID = "1" * 32
RUNNING = b'data: {"status":"running","committed_tasks":1,"elapsed_ms":10}\n\n'
COMPLETED = b'data: {"status":"completed","committed_tasks":2,"elapsed_ms":30}\n\n'


@contextmanager
def stream_replies(*replies):
    pending = iter(replies)
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers.get("Accept")))
            status, body = next(pending)
            self.send_response(status)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield SwarmClient("test-token", f"http://127.0.0.1:{server.server_port}"), requests
        finally:
            server.shutdown()
            thread.join()


def test_events_reconnects_to_the_same_job_after_incomplete_frame():
    with stream_replies(
        (200, RUNNING + b'data: {"status":'),
        (200, b": keepalive\n\n" + RUNNING.replace(b'"elapsed_ms":10', b'"elapsed_ms":20') + COMPLETED),
    ) as (client, requests):
        assert [event["status"] for event in client.events(JOB_ID)] == ["running", "completed"]
        assert requests == [(f"/api/v1/jobs/{JOB_ID}/events", "text/event-stream")] * 2


def test_events_preserves_auth_error_after_disconnect():
    with stream_replies((200, RUNNING), (403, b"Forbidden")) as (client, requests):
        with pytest.raises(HTTPError) as error:
            list(client.events(JOB_ID))
        assert error.value.code == 403
        assert len(requests) == 2


def test_events_stops_after_reconnect_budget():
    with stream_replies((200, RUNNING), (200, RUNNING)) as (client, requests):
        with pytest.raises(SwarmError, match="before the job reached a terminal state"):
            list(client.events(JOB_ID, reconnect_attempts=1))
        assert len(requests) == 2


def test_terminal_event_consumes_chunked_end_before_caller_closes(monkeypatch):
    class Response:
        status = 200
        chunked = True
        lines = iter([COMPLETED.splitlines(keepends=True)[0], b"\n"])
        end_consumed = False

        def readline(self, limit=-1):
            return next(self.lines)

        def read(self, limit):
            assert limit == 1
            self.end_consumed = True
            return b""

    class Connection:
        response = Response()
        closed = False

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return self.response

        def close(self):
            self.closed = True

    connection = Connection()
    client = SwarmClient("test-token")
    monkeypatch.setattr(client, "_connect", lambda: connection)
    with closing(client.events(JOB_ID)) as events:
        assert next(events)["status"] == "completed"
        assert connection.response.end_consumed
    assert connection.closed


@pytest.mark.parametrize("terminal,exit_code", [("completed", 0), ("failed", 1), ("cancelled", 1)])
def test_watch_reports_progress_after_reconnect(capsys, terminal, exit_code):
    final = COMPLETED.replace(b"completed", terminal.encode()).replace(
        b'"committed_tasks":2', b'"committed_tasks":2,"total_tasks":2',
    )
    with stream_replies((200, RUNNING), (200, final)) as (client, requests):
        assert main(["--origin", client._origin, "--token", "test-token", "watch", JOB_ID]) == exit_code
        assert len(requests) == 2
    assert capsys.readouterr().out.splitlines() == ["running", f"{terminal} | 2/2 tiles"]


@pytest.mark.parametrize("persistent,kernel,quarantined,expected", [
    (True, "monte-carlo.v1", False, 0),
    (False, "monte-carlo.v1", False, 1),
    (True, "mandelbrot.v1", False, 1),
    (True, "monte-carlo.v1", True, 1),
])
def test_pilot_check_requires_sqlite_and_a_compatible_worker(capsys, persistent, kernel, quarantined, expected):
    health = {"status": "ok", "database": {
        "ok": True, "configured": persistent, "status": "healthy" if persistent else "memory_only",
    }}
    pool = {"connected_workers": 1, "workers": [{"kernels": [kernel], "quarantined": quarantined}]}
    replies = [(200, json.dumps(body).encode()) for body in (health, pool)]
    with stream_replies(*replies) as (client, requests):
        assert main(["--origin", client._origin, "--token", "test-token", "check"]) == expected
        assert [path for path, _ in requests] == ["/api/v1/health", "/api/v1/resources"]
    output = capsys.readouterr()
    assert "Connected workers: 1" in output.out
    if not persistent:
        assert "SWARM_DB" in output.err
    if kernel != "monte-carlo.v1" or quarantined:
        assert "pair a contributor" in output.err


@pytest.mark.parametrize("matches", [True, False])
def test_result_checks_reference_before_writing(tmp_path, capsys, matches):
    result = b"grid bytes"
    digest = hashlib.sha256(result if matches else b"wrong grid").hexdigest().upper()
    output = tmp_path / "grid.bin"
    output.write_bytes(b"previous output")
    with stream_replies((200, result)) as (client, requests):
        code = main(["--origin", client._origin, "--token", "test-token", "result", JOB_ID,
                     "--output", str(output), "--expect-sha256", digest])
        assert requests == [(f"/api/v1/jobs/{JOB_ID}/result", None)]
    assert code == (0 if matches else 1)
    assert output.read_bytes() == (result if matches else b"previous output")
    captured = capsys.readouterr()
    assert "SHA-256 verified" in captured.out if matches else "verification failed" in captured.err
