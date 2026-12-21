"""Check an isolated relay build with temporary credentials and loopback traffic."""
import argparse
from contextlib import contextmanager
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import posixpath
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

from websockets.sync.client import connect

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy/relay"
ORIGIN = "https://relay.example.org"


_IMPORT_RE = re.compile(
    r"""(?:import\s+(?:[^'"]*?\s+from\s+)?|import\s*\()\s*['"]([^'"]+)['"]"""
)


def _check_module_graph(host: str, roots: list[str]) -> None:
    seen: set[str] = set()
    queue = list(roots)
    while queue:
        path = queue.pop(0)
        if path in seen:
            continue
        seen.add(path)
        client = HTTPConnection(host, timeout=4)
        try:
            client.request("GET", path)
            response = client.getresponse()
            body = response.read()
            if response.status != 200:
                raise RuntimeError(f"Missing imported relay module {path} (HTTP {response.status})")
        finally:
            client.close()
        text = body.decode("utf-8", errors="ignore")
        base_dir = posixpath.dirname(path)
        for ref in _IMPORT_RE.findall(text):
            if ref.startswith("/"):
                resolved = posixpath.normpath(ref)
            elif ref.startswith("./") or ref.startswith("../"):
                resolved = posixpath.normpath(posixpath.join(base_dir, ref))
            else:
                continue
            if resolved not in seen:
                queue.append(resolved)


def _dockerignore_allows(rel_posix: str, lines: list[str]) -> bool:
    allowed = True
    for raw in lines:
        pattern = raw.strip()
        if not pattern or pattern.startswith("#"):
            continue
        negate = pattern.startswith("!")
        pat = pattern[1:] if negate else pattern
        if pat == "**":
            matched = True
        elif pat.endswith("/"):
            matched = rel_posix == pat.rstrip("/") or rel_posix.startswith(pat)
        else:
            matched = rel_posix == pat
        if matched:
            allowed = negate
    return allowed


def check(port, key):
    host = f"127.0.0.1:{port}"
    for path, expected in {
        "/healthz": b'"ok"', "/": b"Join SWARM", "/runtime/worker.mjs": b"postMessage",
        "/runtime/calibration.mjs": b"selectWorkerCount",
        "/kernels/mandelbrot.mjs": b"mandelbrotTile", "/kernels/monte-carlo.mjs": b"monteCarloTile",
        "/kernels/convolution.mjs": b"convolutionTile", "/kernels/webgpu.mjs": b"createConvolutionGpu",
        "/host": None, "/benchmark/status": None, "/benchmark/history": None,
    }.items():
        client = HTTPConnection(host, timeout=4)
        try:
            client.request("GET", path)
            response = client.getresponse()
            body = response.read()
            if expected is None:
                if response.status != 404:
                    raise RuntimeError(f"Unexpected coordinator route {path}")
            elif response.status != 200 or expected not in body:
                raise RuntimeError(f"Missing relay resource {path}")
        finally:
            client.close()
    _check_module_graph(host, ["/runtime/worker.mjs", "/runtime/calibration.mjs"])

    token = secrets.token_hex(32)
    headers = {"Authorization": "Bearer " + key}
    options = dict(proxy=None, open_timeout=4, close_timeout=2)
    with connect(f"ws://{host}/bridge", additional_headers=headers, **options) as bridge:
        bridge.send(hashlib.sha256(token.encode()).hexdigest())
        if bridge.recv(timeout=4) != "ready":
            raise RuntimeError("Relay registration failed")
        with connect(f"ws://{host}/ws/worker", origin=ORIGIN, **options) as worker:
            hello = json.dumps({"type":"worker.hello","v":1,"payload":{
                "join_token":token,"slots":1,"kernels":["mandelbrot.v1"]}})
            worker.send(hello)
            if bridge.recv(timeout=4) != hello:
                raise RuntimeError("Worker registration failed")
            accepted = json.dumps({"type":"worker.accepted","v":1,"payload":{
                "worker_id":"smoke","heartbeat_interval_ms":3000}})
            bridge.send(accepted)
            if worker.recv(timeout=4) != accepted:
                raise RuntimeError("Relay response failed")


@contextmanager
def staged(env):
    # Stage only Dockerfile COPY inputs allowed by Dockerfile.dockerignore. No checkout imports or production DB.
    ignore_lines = (DEPLOY / "Dockerfile.dockerignore").read_text(encoding="utf-8").splitlines()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for line in (DEPLOY / "Dockerfile").read_text().splitlines():
            if not line.startswith("COPY "):
                continue
            _, *sources, destination = line.split()
            target = (root / destination).resolve()
            if not target.is_relative_to(root):
                raise ValueError("Invalid COPY destination")
            target.mkdir(parents=True, exist_ok=True)
            for source in sources:
                path = (ROOT / source).resolve()
                if not path.is_relative_to(ROOT):
                    raise ValueError("Invalid COPY source")
                rel_posix = path.relative_to(ROOT).as_posix()
                if not _dockerignore_allows(rel_posix, ignore_lines):
                    raise RuntimeError(f"Dockerfile COPY source excluded by Dockerfile.dockerignore: {rel_posix}")
                shutil.copyfile(path, target / path.name)
        launcher = """
import socket, uvicorn
from benchmarks.relay_server import server_config
with socket.socket() as sock:
    sock.bind(('127.0.0.1', 0))
    print(sock.getsockname()[1], flush=True)
    uvicorn.Server(server_config()).run(sockets=[sock])
"""
        process = subprocess.Popen([sys.executable, "-E", "-c", launcher], cwd=root,
                                   env=env, stdout=subprocess.PIPE, text=True)
        try:
            port = int(process.stdout.readline())
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError("Relay exited during startup")
                client = HTTPConnection("127.0.0.1", port, timeout=1)
                try:
                    client.request("GET", "/healthz")
                    if client.getresponse().status == 200:
                        break
                except OSError:
                    time.sleep(.05)
                finally:
                    client.close()
            yield port
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            process.stdout.close()
            # Give Windows a brief window to release cwd file locks before TempDir cleanup.
            for _ in range(20):
                try:
                    shutil.rmtree(root)
                    break
                except OSError:
                    time.sleep(0.05)


@contextmanager
def container(env):
    command = ["docker", "compose", "-p", "swarm-smoke-" + secrets.token_hex(5),
               "-f", str(DEPLOY / "compose.yaml")]
    try:
        subprocess.run(command + ["up", "-d", "--build", "--wait", "--wait-timeout", "90"],
                       env=env, check=True)
        yield 8090
    finally:
        subprocess.run(command + ["down"], env=env, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docker", action="store_true")
    args = parser.parse_args()
    key = secrets.token_hex(32)
    env = dict(os.environ, SWARM_RELAY_KEY=key, SWARM_RELAY_ORIGIN=ORIGIN)
    with (container if args.docker else staged)(env) as port:
        check(port, key)
    print("Relay checks passed: HTTP assets, host isolation, two-way WebSocket exchange.")


if __name__ == "__main__":
    main()
