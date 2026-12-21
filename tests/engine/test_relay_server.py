from pathlib import Path
import posixpath
import re
import secrets

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from benchmarks import relay, relay_server


def test_deployment_settings(monkeypatch):
    monkeypatch.setenv("SWARM_RELAY_ORIGIN", "https://relay.example.org")
    monkeypatch.setenv("SWARM_RELAY_KEY", secrets.token_hex(32))
    relay_server.validate_settings()
    for origin in ("http://relay.example.org", "https://relay.example.org/path",
                   "https://relay.example.org:70000", "https://user@relay.example.org"):
        monkeypatch.setenv("SWARM_RELAY_ORIGIN", origin)
        with pytest.raises(ValueError):
            relay_server.validate_settings()
    monkeypatch.setenv("SWARM_RELAY_ORIGIN", "https://relay.example.org")
    monkeypatch.setenv("SWARM_RELAY_KEY", "short")
    with pytest.raises(ValueError):
        relay_server.validate_settings()


def test_relay_assets_and_health():
    with TestClient(relay.app) as client:
        assert client.get("/healthz").json() == {"status": "ok"}
        assert client.get("/").headers["referrer-policy"] == "no-referrer"
        for path in (
            "/runtime/worker.mjs",
            "/runtime/calibration.mjs",
            "/kernels/mandelbrot.mjs",
            "/kernels/monte-carlo.mjs",
            "/kernels/convolution.mjs",
            "/kernels/webgpu.mjs",
        ):
            res = client.get(path)
            assert res.status_code == 200
            assert res.headers["x-content-type-options"] == "nosniff"
        assert client.get("/runtime/playground.html").status_code == 404
        assert client.get("/runtime/webgpu-check.html").status_code == 404
        assert client.get("/benchmark/history").status_code == 404


def test_relay_origin_normalizes_https_default_port(monkeypatch):
    monkeypatch.setenv("SWARM_RELAY_ORIGIN", "https://relay.example.org:443")
    with TestClient(relay.app) as client:
        with client.websocket_connect("/ws/worker", headers={"origin": "https://relay.example.org"}):
            assert relay.connections["/ws/worker"] == 1
        assert relay.connections["/ws/worker"] == 0


def test_relay_docker_includes_recursive_worker_imports():
    root = Path(__file__).resolve().parents[2]
    deploy = root / "deploy/relay"
    copied = set()
    for line in (deploy / "Dockerfile").read_text(encoding="utf-8").splitlines():
        if line.startswith("COPY "):
            _, *sources, _ = line.split()
            copied.update(sources)
    ignore_lines = (deploy / "Dockerfile.dockerignore").read_text(encoding="utf-8").splitlines()
    import_re = re.compile(r"""(?:import\s+(?:[^'"]*?\s+from\s+)?|import\s*\()\s*['"]([^'"]+)['"]""")

    route_map = {
        "/runtime/": "packages/worker-runtime/",
        "/kernels/": "packages/compute-kernels/",
    }

    def to_repo(url_path):
        for prefix, repo_prefix in route_map.items():
            if url_path.startswith(prefix):
                return repo_prefix + url_path[len(prefix):]
        raise AssertionError(f"Unmapped import {url_path}")

    seen = set()
    queue = ["/runtime/worker.mjs", "/runtime/calibration.mjs"]
    while queue:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        rel = to_repo(url)
        assert rel in copied, f"{rel} missing from deploy/relay/Dockerfile"
        assert f"!{rel}" in [ln.strip() for ln in ignore_lines], f"{rel} missing from Dockerfile.dockerignore"
        text = (root / rel).read_text(encoding="utf-8")
        base_dir = posixpath.dirname(url)
        for ref in import_re.findall(text):
            if ref.startswith("./") or ref.startswith("../"):
                queue.append(posixpath.normpath(posixpath.join(base_dir, ref)))
            elif ref.startswith("/"):
                queue.append(posixpath.normpath(ref))


def test_capacity_released_after_close(monkeypatch):
    origin = "https://relay.example.org"
    monkeypatch.setenv("SWARM_RELAY_ORIGIN", origin)
    monkeypatch.setattr(relay, "MAX_WORKERS", 1)
    with TestClient(relay.app) as client:
        with client.websocket_connect("/ws/worker", headers={"origin": origin}):
            with pytest.raises(WebSocketDisconnect) as rejected:
                with client.websocket_connect("/ws/worker", headers={"origin": origin}):
                    pass
            assert rejected.value.code == 1013
            assert relay.connections["/bridge"] == 0
        assert relay.connections["/ws/worker"] == 0
