import json
import subprocess

import pytest

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from benchmarks import lan_probe as probe
from apps.coordinator.engine.service import EngineService, KERNEL


HEADERS = {"origin": "http://testserver"}


@pytest.fixture
def fresh_job(monkeypatch):
    engine = EngineService(lease_ms=30000)

    job = engine.create_job({
        "kernel": KERNEL,
        "image_width": 64,
        "image_height": 64,
        "max_iterations": 512
    })

    monkeypatch.setattr(probe, "engine", engine)
    monkeypatch.setattr(probe, "JOB_ID", job["job_id"])
    monkeypatch.setattr(probe, "active_connections", set())

    return engine, job["job_id"]


def join(ws, token):
    ws.send_json({
        "v": 1,
        "type": "worker.hello",
        "payload": {
            "join_token": token,
            "slots": 1,
            "kernels": [KERNEL]
        }
    })
    return ws.receive_json()


def request_task(ws, worker_id):
    ws.send_json({
        "v": 1,
        "type": "worker.ready",
        "payload": {
            "worker_id": worker_id,
            "free_slots": 1
        }
    })
    return ws.receive_json()


def test_invalid_join_token(fresh_job):
    with TestClient(probe.app) as client:
        with client.websocket_connect(
            "/ws/worker", headers=HEADERS
        ) as ws:
            with pytest.raises(WebSocketDisconnect) as exc:
                join(ws, probe.JOIN_TOKEN + "-invalid")

            assert exc.value.code == 1008


def test_remote_computation(fresh_job):
    engine, job_id = fresh_job

    with TestClient(probe.app) as client:
        with client.websocket_connect(
            "/ws/worker", headers=HEADERS
        ) as ws:

            accepted = join(ws, probe.JOIN_TOKEN)
            assert accepted["type"] == "worker.accepted"

            worker_id = accepted["payload"]["worker_id"]
            assignment = request_task(ws, worker_id)

            assert assignment["type"] == "task.assign"

            task = assignment["payload"]

            process = subprocess.run(
                ["node", "benchmarks/local_worker.mjs"],
                input=json.dumps(task["input"]) + "\n",
                capture_output=True,
                text=True,
                check=True,
                timeout=30
            )

            result = json.loads(process.stdout)
            assert "error" not in result

            ws.send_json({
                "v": 1,
                "type": "task.result",
                "payload": {
                    "job_id": task["job_id"],
                    "task_id": task["task_id"],
                    "attempt_id": task["attempt_id"],
                    "iterations": result["iterations"],
                    "compute_ms": result["compute_ms"]
                }
            })

            ack = ws.receive_json()

            assert ack["type"] == "task.ack"
            assert ack["payload"]["status"] == "committed"

            snapshot = engine.get_job(job_id)

            assert snapshot["status"] == "completed"
            assert snapshot["committed_tasks"] == 1
            assert list(engine.get_image(job_id)) == result["iterations"]


def test_disconnected_worker_recovery(fresh_job):
    with TestClient(probe.app) as client:
        with client.websocket_connect(
            "/ws/worker", headers=HEADERS
        ) as ws:

            accepted = join(ws, probe.JOIN_TOKEN)
            worker_id = accepted["payload"]["worker_id"]

            first = request_task(ws, worker_id)
            assert first["type"] == "task.assign"

            ws.send_json({
                "v": 1,
                "type": "worker.leave",
                "payload": {
                    "worker_id": worker_id
                }
            })

            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()

        with client.websocket_connect(
            "/ws/worker", headers=HEADERS
        ) as ws:

            accepted = join(ws, probe.JOIN_TOKEN)
            worker_id = accepted["payload"]["worker_id"]

            second = request_task(ws, worker_id)

            assert second["type"] == "task.assign"

            assert (
                first["payload"]["task_id"]
                == second["payload"]["task_id"]
            )

            assert (
                first["payload"]["attempt_id"]
                != second["payload"]["attempt_id"]
            )
