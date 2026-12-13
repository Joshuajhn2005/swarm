import asyncio
import hashlib
import json
import secrets
import struct
import time

from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from jsonschema import Draft202012Validator, ValidationError

from apps.coordinator.engine.service import EngineService, KERNEL


ROOT = Path(__file__).resolve().parents[1]

app = FastAPI(title="SWARM LAN Integration Probe")

engine = EngineService(lease_ms=30000)

JOIN_TOKEN = secrets.token_hex(4)

schema = json.loads(
    (ROOT / "packages/protocol/worker-message.schema.json")
    .read_text(encoding="utf-8")
)

validator = Draft202012Validator(schema)

job = engine.create_job({
    "kernel": KERNEL,
    "image_width": 512,
    "image_height": 512,
    "max_iterations": 1024
})

JOB_ID = job["job_id"]

active_connections = set()

print("\nSWARM LAN INTEGRATION PROBE")
print(f"Join code: {JOIN_TOKEN}")
print(f"Job ID: {JOB_ID}")
print("Waiting for computational workers...\n")


def message(kind, **payload):
    return {
        "v": 1,
        "type": kind,
        "payload": payload
    }


@app.get("/")
async def worker_page():
    return FileResponse(
        ROOT / "benchmarks/lan_worker.html"
    )


@app.websocket("/ws/worker")
async def worker_connection(ws: WebSocket):

    # Only permit connections from the served worker page.
    expected_origin = "http://" + ws.headers.get("host", "")

    if ws.headers.get("origin") != expected_origin:
        await ws.close(code=1008)
        return

    await ws.accept()

    worker_id = None

    try:

        # Wait for the worker's joining message.
        raw = await asyncio.wait_for(
            ws.receive_text(), timeout=15
        )

        hello = json.loads(raw)
        validator.validate(hello)

        if hello["type"] != "worker.hello":
            await ws.close(code=1008)
            return

        payload = hello["payload"]

        if not secrets.compare_digest(
            payload["join_token"], JOIN_TOKEN
        ):
            await ws.close(code=1008)
            return

        if (
            payload["slots"] != 1
            or KERNEL not in payload["kernels"]
            or len(active_connections) >= 4
        ):
            await ws.close(code=1008)
            return

        worker_id = uuid4().hex

        engine.on_worker_join(
            worker_id,
            payload["kernels"],
            1
        )

        active_connections.add(worker_id)

        print(f"Worker connected: {worker_id[:8]}")

        await ws.send_json(message(
            "worker.accepted",
            worker_id=worker_id,
            heartbeat_interval_ms=3000
        ))

        while True:

            raw = await asyncio.wait_for(
                ws.receive_text(), timeout=15
            )

            msg = json.loads(raw)

            validator.validate(msg)

            kind = msg["type"]
            payload = msg["payload"]

            now = time.monotonic()

            if "worker_id" in payload:
                if payload["worker_id"] != worker_id:
                    await ws.close(code=1008)
                    return

            if kind == "worker.ready":

                assignment = engine.on_worker_ready(
                    worker_id,
                    payload["free_slots"],
                    now
                )

                await ws.send_json(assignment)

            elif kind == "task.result":

                ack = engine.on_worker_result(
                    worker_id,
                    payload,
                    now
                )

                await ws.send_json(ack)

                if ack["payload"]["status"] != "committed":
                    await ws.close(code=1008)
                    return

                snapshot = engine.get_job(JOB_ID)

                print(
                    f"Worker {worker_id[:8]} | "
                    f"Completed "
                    f"{snapshot['committed_tasks']}/"
                    f"{snapshot['total_tasks']} tiles"
                )

                if snapshot["status"] == "completed":

                    pixels = engine.get_image(JOB_ID)

                    digest = hashlib.sha256(
                        struct.pack(
                            f"<{len(pixels)}H", *pixels
                        )
                    ).hexdigest()

                    print("\nREMOTE COMPUTATION COMPLETE")
                    print(f"Pixels received: {len(pixels)}")
                    print(f"SHA-256: {digest}")
                    print(engine.list_workers())

            elif kind == "task.failed":

                ack = engine.on_worker_failed(
                    worker_id,
                    payload,
                    now
                )

                await ws.send_json(ack)

                await ws.close(code=1000)
                return

            elif kind == "worker.heartbeat":

                engine.tick(now)

            elif kind == "worker.leave":

                await ws.close(code=1000)
                return

            else:
                await ws.close(code=1008)
                return

    except WebSocketDisconnect:
        pass

    except (ValueError, ValidationError, asyncio.TimeoutError):
        await ws.close(code=1008)

    finally:

        if worker_id is not None:

            engine.on_worker_leave(
                worker_id,
                time.monotonic()
            )

            active_connections.discard(worker_id)

            print(f"Worker disconnected: {worker_id[:8]}")


app.mount(
    "/runtime",
    StaticFiles(directory=ROOT / "packages/worker-runtime"),
    name="runtime"
)

app.mount(
    "/kernels",
    StaticFiles(directory=ROOT / "packages/compute-kernels"),
    name="kernels"
)
