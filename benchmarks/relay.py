"""Single-process rendezvous for one-use SWARM invitations. No coordinator routes."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import secrets

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse

ROOT = Path(__file__).resolve().parents[1]
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
STATIC_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "frame-ancestors 'none'; base-uri 'none'; object-src 'none'",
}
ALLOWED_RUNTIME_FILES = {
    "worker.mjs": ROOT / "packages/worker-runtime/worker.mjs",
    "calibration.mjs": ROOT / "packages/worker-runtime/calibration.mjs",
}
ALLOWED_KERNEL_FILES = {
    "mandelbrot.mjs": ROOT / "packages/compute-kernels/mandelbrot.mjs",
    "monte-carlo.mjs": ROOT / "packages/compute-kernels/monte-carlo.mjs",
    "convolution.mjs": ROOT / "packages/compute-kernels/convolution.mjs",
    "webgpu.mjs": ROOT / "packages/compute-kernels/webgpu.mjs",
}
_HEX64_RE = re.compile(r"^[a-f0-9]{64}$")
waiting = {}
MAX_BRIDGES = 32
MAX_WORKERS = 64
connections = {"/bridge": 0, "/ws/worker": 0}


class ConnectionLimit:
    """Reserve separate space for coordinators and contributors."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path")
        if scope["type"] != "websocket" or path not in connections:
            return await self.app(scope, receive, send)
        limit = MAX_BRIDGES if path == "/bridge" else MAX_WORKERS
        if connections[path] >= limit:
            await send({"type": "websocket.close", "code": 1013})
            return
        connections[path] += 1
        try:
            await self.app(scope, receive, send)
        finally:
            connections[path] -= 1


app.add_middleware(ConnectionLimit)


@app.get("/healthz")
async def health():
    return {"status": "ok"}


def _normalize_origin(origin: str) -> str:
    if origin.startswith("https://") and origin.endswith(":443"):
        return origin[:-4]
    return origin


@app.get("/")
async def page():
    return FileResponse(ROOT / "benchmarks/lan_worker.html", headers=STATIC_HEADERS)


@app.get("/runtime/{name}")
async def runtime_asset(name: str):
    path = ALLOWED_RUNTIME_FILES.get(name)
    if path is None or not path.exists():
        raise HTTPException(404, "Not found")
    return FileResponse(path, media_type="text/javascript", headers=STATIC_HEADERS)


@app.get("/kernels/{name}")
async def kernel_asset(name: str):
    path = ALLOWED_KERNEL_FILES.get(name)
    if path is None or not path.exists():
        raise HTTPException(404, "Not found")
    return FileResponse(path, media_type="text/javascript", headers=STATIC_HEADERS)


async def forward(source, target):
    while True:
        event = await source.receive()
        if event.get("type") == "websocket.disconnect":
            raise WebSocketDisconnect()
        if event.get("bytes") is not None:
            data = event["bytes"]
            if len(data) > 1048576:
                await source.close(code=1009)
                raise WebSocketDisconnect()
            await target.send_bytes(data)
        else:
            message = event.get("text", "")
            if len(message.encode("utf-8")) > 1048576:
                await source.close(code=1009)
                raise WebSocketDisconnect()
            await target.send_text(message)


@app.websocket("/bridge")
async def bridge(ws: WebSocket):
    key = os.getenv("SWARM_RELAY_KEY", "")
    if (len(key) < 32 or "origin" in ws.headers or
            not secrets.compare_digest(ws.headers.get("authorization", "").encode(),
                                       ("Bearer " + key).encode())):
        await ws.close(code=1008)
        return
    await ws.accept()
    digest = None
    future = asyncio.get_running_loop().create_future()
    tasks = []
    try:
        digest = await asyncio.wait_for(ws.receive_text(), 10)
        if not _HEX64_RE.match(digest) or digest in waiting:
            return
        waiting[digest] = future
        await ws.send_text("ready")
        first = asyncio.create_task(ws.receive_text())
        tasks.append(first)
        done, _ = await asyncio.wait([first, future], timeout=900,
                                     return_when=asyncio.FIRST_COMPLETED)
        if future not in done or first in done:
            return
        worker, hello, finished = future.result()
        await ws.send_text(hello)

        async def downstream():
            await worker.send_text(await first)
            await forward(ws, worker)

        tasks.append(asyncio.create_task(downstream()))
        tasks.append(asyncio.create_task(forward(worker, ws)))
        await asyncio.wait(tasks[1:], return_when=asyncio.FIRST_COMPLETED)
    except (WebSocketDisconnect, TimeoutError, RuntimeError, OSError, KeyError):
        pass
    finally:
        if waiting.get(digest) is future:
            del waiting[digest]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if future.done() and not future.cancelled():
            future.result()[2].set()
        try:
            await ws.close()
        except (RuntimeError, OSError):
            pass


@app.websocket("/ws/worker")
async def worker(ws: WebSocket):
    expected_origin = _normalize_origin(os.getenv("SWARM_RELAY_ORIGIN", ""))
    actual_origin = _normalize_origin(ws.headers.get("origin", ""))
    if not expected_origin or not actual_origin or actual_origin != expected_origin:
        await ws.close(code=1008)
        return
    await ws.accept()
    try:
        raw = await asyncio.wait_for(ws.receive_text(), 15)
        if len(raw.encode("utf-8")) > 4096:
            raise ValueError()
        msg = json.loads(raw)
        token = msg["payload"]["join_token"]
        if msg["type"] != "worker.hello" or not isinstance(token, str):
            raise ValueError()
        digest = hashlib.sha256(token.encode()).hexdigest()
        future = waiting.pop(digest, None)
        if future is None:
            raise ValueError()
        finished = asyncio.Event()
        future.set_result((ws, raw, finished))
        await finished.wait()
        await ws.close()
    except (KeyError, TypeError, ValueError, TimeoutError):
        try:
            await ws.close(code=1008)
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass
    except (WebSocketDisconnect, RuntimeError, OSError):
        pass
