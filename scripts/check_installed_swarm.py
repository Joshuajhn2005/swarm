"""Smoke-test the installed coordinator over loopback from an isolated interpreter."""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Thread
import time
from urllib.request import urlopen

import uvicorn


ROUTES = {
    "/healthz": b'"status":"ok"',
    "/readyz": b'"status":"ready"',
    "/host": b"SWARM Host Console",
    "/": b"Join SWARM",
    "/runtime/worker.mjs": b"onmessage",
    "/runtime/calibration.mjs": b"export",
    "/kernels/webgpu.mjs": b"export",
    "/kernels/convolution.mjs": b"export",
    "/image-batch/": b"<html",
    "/image-batch/page.mjs": b"import",
}


def main():
    with TemporaryDirectory(prefix="swarm-install-") as workdir, socket.socket() as listener:
        os.environ["SWARM_DB"] = str(Path(workdir) / "smoke.sqlite3")
        with redirect_stdout(io.StringIO()):
            from apps.coordinator.server import app

        listener.bind(("127.0.0.1", 0))
        address, port = listener.getsockname()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.02)
            if not server.started:
                raise RuntimeError("Installed coordinator did not start")

            for route, expected in ROUTES.items():
                with urlopen(f"http://{address}:{port}{route}", timeout=5) as response:
                    if expected not in response.read():
                        raise RuntimeError(f"Unexpected response from {route}")
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            if thread.is_alive():
                raise RuntimeError("Installed coordinator did not stop")

    print("Installed SWARM coordinator served health checks and browser assets.")


if __name__ == "__main__":
    main()
