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
    monkeypatch.setattr(probe, "report", probe.LanReport())
    monkeypatch.setattr(probe, "scheduler", probe.BatchScheduler("single"))
    monkeypatch.setattr(probe, "benchmark_elapsed", None)
    monkeypatch.setattr(probe, "active_connections", set())
    monkeypatch.setattr(probe, "worker_sockets", {})
    monkeypatch.setattr(probe, "worker_kernels", {})
    engine = EngineService(lease_ms=30000)

    job = engine.create_job({
        "kernel": KERNEL,
        "image_width": 64,
        "image_height": 64,
        "max_iterations": 512
    })

    monkeypatch.setattr(probe, "engine", engine)
    monkeypatch.setattr(probe, "JOB_ID", job["job_id"])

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


def test_local_job_api_reuses_cpu_and_gpu_workers(session):
    url = "/api/v1/jobs"
    request = {"kernel": "monte-carlo.v1", "size": 65, "iterations": 1, "scheduling": "single"}
    assert session.post(url, json=request, headers={"x-host-token": "wrong"}).status_code == 403
    assert session.post(url, json={**request, "code": "arbitrary"}).status_code == 422
    assert session.post(url, json=request).status_code == 409
    with session.websocket_connect("/ws/worker", headers=HEADERS) as cpu, \
            session.websocket_connect("/ws/worker", headers=HEADERS) as gpu:
        workers = []
        for socket, backend in ((cpu, "cpu"), (gpu, "webgpu")):
            socket.send_json(probe.message("worker.hello", join_token=probe.JOIN_TOKEN,
                slots=1, kernels=["monte-carlo.v1"], participant_nonce="ab" * 16, backend=backend))
            workers.append((socket, socket.receive_json()["payload"]["worker_id"], backend))
        previous = None
        for _ in range(2):
            response = session.post(url, json=request)
            assert response.status_code == 201
            path = f"{url}/{response.json()['job_id']}"
            if previous:
                assert session.get(previous).json()["job"]["status"] == "completed"
                assert session.post(previous + "/cancel").status_code == 404
            assert session.get(path + "/result").status_code == 409
            for socket, worker_id, backend in workers * 2:
                task = request_task(socket, worker_id)["payload"]
                count = task["input"]["width"] * task["input"]["height"]
                ids = {key: task[key] for key in probe.TASK_IDS}
                socket.send_json(probe.message("task.result", **ids,
                    iterations=[1] * count, compute_ms=1, backend=backend))
                assert socket.receive_json()["payload"]["status"] == "committed"
            report = session.get(path).json()
            assert report["job"]["status"] == "completed"
            assert [worker["tiles_by_backend"] for worker in report["workers"]] == [
                {"cpu": 2}, {"webgpu": 2}]
            assert session.get(path + "/result").content == b"\x01\x00" * (65 * 65)
            previous = path


def test_required_gpu_requeues_wrong_backend_and_blocks_cpu(session):
    url = "/api/v1/jobs"
    request = {"kernel": "monte-carlo.v1", "size": 64, "iterations": 1,
               "scheduling": "single", "backend_policy": "webgpu"}

    def join_backend(socket, backend):
        socket.send_json(probe.message("worker.hello", join_token=probe.JOIN_TOKEN,
            slots=1, kernels=["monte-carlo.v1"], backend=backend))
        return socket.receive_json()["payload"]["worker_id"]

    def result(socket, task, backend):
        socket.send_json(probe.message("task.result", **{key:task[key] for key in probe.TASK_IDS},
            iterations=[1]*4096, compute_ms=1, backend=backend))

    with session.websocket_connect("/ws/worker", headers=HEADERS) as cpu:
        cpu_id = join_backend(cpu, "cpu")
        assert session.post(url, json=request).status_code == 409
        assert session.post(url, json={**request, "kernel":KERNEL}).status_code == 400
        with session.websocket_connect("/ws/worker", headers=HEADERS) as gpu:
            gpu_id = join_backend(gpu, "webgpu")
            job = session.post(url, json=request).json()
            path = f"{url}/{job['job_id']}"
            assert job["backend_policy"] == "webgpu"
            assert request_task(cpu, cpu_id)["type"] == "worker.idle"
            first = request_task(gpu, gpu_id)["payload"]
            assert first["backend"] == "webgpu"
            result(gpu, first, "cpu")
            with pytest.raises(WebSocketDisconnect):
                gpu.receive_json()
        assert session.get(path).json()["job"]["committed_tasks"] == 0
        assert request_task(cpu, cpu_id)["type"] == "worker.idle"
        with session.websocket_connect("/ws/worker", headers=HEADERS) as replacement:
            replacement_id = join_backend(replacement, "webgpu")
            retry = request_task(replacement, replacement_id)["payload"]
            assert retry["task_id"] == first["task_id"]
            assert retry["attempt_id"] != first["attempt_id"]
            result(replacement, retry, "webgpu")
            assert replacement.receive_json()["payload"]["status"] == "committed"
            assert session.get(path).json()["job"]["status"] == "completed"

            cpu_job = session.post(url, json={**request, "backend_policy":"cpu"}).json()
            forced = request_task(replacement, replacement_id)["payload"]
            assert forced["backend"] == "cpu"
            assert forced["job_id"] == cpu_job["job_id"]
            result(replacement, forced, "cpu")
            assert replacement.receive_json()["payload"]["status"] == "committed"
            assert probe.report.workers[replacement_id]["preferred_backend"] == "webgpu"


def test_required_gpu_recovers_inflight_batch_and_keeps_reference(session):
    from benchmarks.local_cluster import WORKER, compute
    from benchmarks.lan_report import MONTE_CARLO_REFERENCES

    url = "/api/v1/jobs"
    kernel = "monte-carlo.v1"

    def connect_backend(ws, backend):
        ws.send_json(probe.message("worker.hello", join_token=probe.JOIN_TOKEN,
                                  slots=1, kernels=[kernel], backend=backend))
        return ws.receive_json()["payload"]["worker_id"]

    def receive_batch(ws, worker_id):
        ws.send_json(probe.message("worker.ready", worker_id=worker_id, free_slots=1))
        batch = ws.receive_json()
        assert isinstance(batch, list) and batch
        assert all(task["payload"]["backend"] == "webgpu" for task in batch)
        return [task["payload"] for task in batch]

    def commit_batch(ws, batch, process):
        results = []
        for task in batch:
            data = compute(process, {**task["input"], "kernel":kernel})
            data.update({key:task[key] for key in probe.TASK_IDS})
            results.append(probe.message("task.result", **data, backend="webgpu"))
        ws.send_json(results)
        acks = ws.receive_json()
        assert len(acks) == len(batch)
        assert all(ack["payload"]["status"] == "committed" for ack in acks)

    with subprocess.Popen(["node", str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as process:
        try:
            with session.websocket_connect("/ws/worker", headers=HEADERS) as cpu:
                cpu_id = connect_backend(cpu, "cpu")
                with session.websocket_connect("/ws/worker", headers=HEADERS) as original:
                    original_id = connect_backend(original, "webgpu")
                    response = session.post(url, json=dict(kernel=kernel, size=256,
                        iterations=1024, scheduling="fixed", backend_policy="webgpu"))
                    assert response.status_code == 201
                    path = f"{url}/{response.json()['job_id']}"
                    commit_batch(original, receive_batch(original, original_id), process)
                    lost = {task["task_id"]:task["attempt_id"]
                            for task in receive_batch(original, original_id)}
                    assert len(lost) == 4
                    original.send_json(probe.message("worker.leave", worker_id=original_id))
                    with pytest.raises(WebSocketDisconnect):
                        original.receive_json()
                assert session.get(path).json()["job"]["committed_tasks"] == 4
                assert request_task(cpu, cpu_id)["type"] == "worker.idle"

                with session.websocket_connect("/ws/worker", headers=HEADERS) as replacement:
                    replacement_id = connect_backend(replacement, "webgpu")
                    attempts = {}
                    for _ in range(3):
                        tasks = receive_batch(replacement, replacement_id)
                        attempts.update({task["task_id"]:task["attempt_id"] for task in tasks})
                        commit_batch(replacement, tasks, process)
                    assert all(attempts[tile] != attempt for tile, attempt in lost.items())
                    report = session.get(path).json()
                    assert report["job"]["committed_tasks"] == 16
                    assert report["report"]["sha256"] == MONTE_CARLO_REFERENCES[256, 1024]
                    assert report["report"]["matches_reference"] is True
                    assert {w["worker_id"]:w["tiles_by_backend"] for w in report["workers"]} == {
                        cpu_id:{}, original_id:{"webgpu":4}, replacement_id:{"webgpu":12},
                    }
        finally:
            process.terminate()


def test_adaptive_slots_park_with_hysteresis_and_keep_distinct_backends():
    scheduler = probe.BatchScheduler("adaptive")
    workers = {"a": ("laptop", "cpu"), "b": ("laptop", "cpu"),
               "c": ("laptop", "webgpu"), "d": ("phone", "cpu")}
    assert scheduler.eligible(workers, 20) == set(workers)
    assert scheduler.eligible(workers, 8) == {"a", "c", "d"}
    assert scheduler.eligible(workers, 10) == {"a", "c", "d"}
    assert scheduler.eligible(workers, 13) == set(workers)
    scheduler.eligible(workers, 1)
    del workers["a"]
    assert scheduler.eligible(workers, 1) == set(workers)


def test_adaptive_scheduler_carries_only_recent_connected_samples():
    previous = probe.BatchScheduler("adaptive")
    previous.observe("gpu", 4, .02, sampled_at=90)
    previous.observe("stale", 4, .04, sampled_at=60)
    previous.observe("gone", 4, .03, sampled_at=95)
    previous.parked.add("gpu")
    current = probe.BatchScheduler("adaptive")
    current.seed_from(previous, {"gpu", "stale", "new"}, now=100)
    assert current.limit("gpu", 100, 3) == 4
    assert set(current.seconds_per_tile) == {"gpu"}
    assert not current.parked
    current.forget("gpu")
    assert current.limit("gpu", 100, 3) == 1
    assert not current.last_sample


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

@pytest.fixture
def session(monkeypatch):
    monkeypatch.setattr(probe, "recent_reports", probe.deque(maxlen=100))
    monkeypatch.setattr(probe, "engine", EngineService())
    monkeypatch.setattr(probe, "JOB_ID", None)
    monkeypatch.setattr(probe, "active_connections", set())
    monkeypatch.setattr(probe, "worker_sockets", {})
    monkeypatch.setattr(probe, "worker_kernels", {})
    monkeypatch.setattr(probe, "report", probe.LanReport())
    monkeypatch.setattr(probe, "scheduler", probe.BatchScheduler("single"))
    monkeypatch.setattr(probe, "benchmark_started_at", None)
    monkeypatch.setattr(probe, "benchmark_elapsed", None)
    with TestClient(probe.app, client=("127.0.0.1", 50000)) as host:
        host.headers["x-host-token"] = probe.HOST_TOKEN
        yield host


def test_start_controls(session):
    url = "/benchmark/start"
    assert session.get("/benchmark/join-window", headers={"x-host-token": ""}).json() == "waiting"
    with TestClient(probe.app, client=("192.0.2.5", 1234)) as remote:
        assert remote.get("/benchmark/join-window").status_code == 403
        assert remote.get("/benchmark/status", headers=session.headers).status_code == 403
        assert remote.post(url, headers=session.headers).status_code == 403
    assert session.post(url, headers={"x-host-token": "bad"}).status_code == 403
    assert session.post(url).status_code == 409
    assert session.post(url + "?expected_workers=5").status_code == 400
    assert session.get("/benchmark/status").json()["report"] is None


def test_history_requires_local_host_token(session):
    assert session.get("/benchmark/history").json() == {"persistent": False, "runs": []}
    assert session.get("/benchmark/history", headers={"x-host-token": "wrong"}).status_code == 403
    with TestClient(probe.app, client=("192.0.2.5", 1234)) as remote:
        assert remote.get("/benchmark/history", headers=session.headers).status_code == 403


def test_late_join_and_output(session):
    from contextlib import ExitStack
    from benchmarks.local_cluster import compute, WORKER

    with ExitStack() as stack:
        def connect(client):
            ws = stack.enter_context(client.websocket_connect("/ws/worker", headers=HEADERS))
            wid = join(ws, probe.JOIN_TOKEN)["payload"]["worker_id"]
            process = stack.enter_context(subprocess.Popen(
                ["node", str(WORKER)], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, text=True
            ))
            stack.callback(process.terminate)
            return ws, wid, process

        def commit(worker):
            ws, wid, process = worker
            task = request_task(ws, wid)["payload"]
            result = compute(process, task["input"])
            result.update({k: task[k] for k in ("job_id", "task_id", "attempt_id")})
            ws.send_json(probe.message("task.result", **result))
            assert ws.receive_json()["payload"]["status"] == "committed"

        host = connect(session)
        assert request_task(*host[:2])["type"] == "worker.idle"
        assert session.post("/benchmark/start?expected_workers=2").status_code == 409
        assert session.post("/benchmark/start").json()["total_tasks"] == 256
        assert session.get("/benchmark/join-window").json() == "waiting"
        assert session.post("/benchmark/start").status_code == 409
        commit(host)
        assert session.get("/benchmark/join-window").json() == "open"
        partial = session.get("/benchmark/status").json()["report"]
        assert partial["committed_pixels"] == 4096
        assert partial["matches_reference"] is None

        workers = [host]
        for ip in ["192.0.2.1", "192.0.2.2", "192.0.2.2"]:
            client = stack.enter_context(TestClient(probe.app, client=(ip, 50000)))
            workers.append(connect(client))
        for i in range(1, 256):
            commit(workers[i % 4])

        status = session.get("/benchmark/status").json()
        report = status["report"]
        assert status["job"]["status"] == "completed"
        assert session.get("/benchmark/join-window").json() == "closed"
        assert report["matches_reference"] is True
        assert report["remote_contributing_addresses"] == 2
        assert report["host_contributed"] and report["late_contributor"]
        assert report["committed_pixels"] == 1024**2
        assert report["pixels_per_second"] == 1024**2 / status["elapsed_seconds"]
        assert [w["completed_tasks"] for w in status["workers"]] == [64] * 4
        assert sum(w["committed_pixels"] for w in status["workers"]) == 1024**2
        assert "192.0.2." not in json.dumps(status)


def test_rejected_result_does_not_count(session):
    with session.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        wid = join(ws, probe.JOIN_TOKEN)["payload"]["worker_id"]
        session.post("/benchmark/start?size=65")
        task = request_task(ws, wid)["payload"]
        ids = {k: task[k] for k in ("job_id", "task_id", "attempt_id")}
        ws.send_json(probe.message("task.result", **ids, iterations=[0], compute_ms=1))
        assert ws.receive_json()["payload"]["status"] == "rejected"
    status = session.get("/benchmark/status").json()
    assert status["report"]["committed_pixels"] == 0
    assert status["report"]["pixels_per_second"] is None
    assert not status["report"]["host_contributed"]
    assert status["workers"][0]["throughput_pixels_per_s"] is None
    assert "timing" not in status["workers"][0]

def test_checksum_mismatch_and_unverified_settings():
    report = probe.LanReport()
    report.settings = (512, 1024)
    report.digest = "0" * 64
    assert report.snapshot(1)["matches_reference"] is False
    report.settings = (65, 1024)
    assert report.snapshot(1)["matches_reference"] is None


def test_timing_uses_only_plausible_worker_compute_samples():
    report = probe.LanReport()
    report.register("worker", None, True, 0)
    for compute in (3, 11, float("nan")):
        report.record_timing(
            "worker", in_flight_ms=10, result_processing_ms=2, compute_ms=compute,
            between_assignments_ms=None if compute == 3 else 4,
        )
    assert report.workers["worker"]["timing"] == {
        "completed_dispatches": 3,
        "compute_samples": 1,
        "between_assignments_samples": 2,
        "in_flight_ms": 30,
        "result_processing_ms": 6,
        "reported_compute_ms": 3,
        "non_compute_in_flight_ms": 7,
        "between_assignments_ms": 8,
    }


@pytest.mark.parametrize("mode", ["fixed", "adaptive"])
def test_batched_output(session, mode, tmp_path):
    from benchmarks.local_cluster import compute, WORKER

    path = tmp_path / "reports.sqlite3"
    if mode == "fixed":
        probe.engine.store = probe.JobStore(path)

    with session.websocket_connect("/ws/worker", headers=HEADERS) as ws, subprocess.Popen(
        ["node", str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as process:
        wid = join(ws, probe.JOIN_TOKEN)["payload"]["worker_id"]
        url = f"/benchmark/start?size=512&iterations=1024&scheduling={mode}"
        assert session.post(url).json()["total_tasks"] == 64
        count = 0
        sizes = []
        try:
            while count < 64:
                assignments = request_task(ws, wid)
                assert 1 <= len(assignments) <= 4
                if not count:
                    running = session.get("/benchmark/status").json()
                sizes.append(len(assignments))
                results = []
                for assignment in assignments:
                    task = assignment["payload"]
                    payload = compute(process, task["input"])
                    payload.update({key: task[key] for key in probe.TASK_IDS})
                    results.append(probe.message("task.result", **payload))
                ws.send_json(results)
                acks = ws.receive_json()
                assert len(acks) == len(results)
                assert all(ack["payload"]["status"] == "committed" for ack in acks)
                count += len(results)
        finally:
            process.terminate()
    status = session.get("/benchmark/status").json()
    assert status["report"]["matches_reference"]
    assert status["report"]["scheduling"] == mode
    assert status["workers"][0]["completed_tasks"] == 64
    timing = status["workers"][0]["timing"]
    assert timing["completed_dispatches"] == len(sizes)
    assert timing["compute_samples"] == len(sizes)
    assert timing["between_assignments_samples"] == len(sizes) - 1
    assert timing["in_flight_ms"] > 0
    assert timing["result_processing_ms"] > 0
    assert timing["protocol_decode_ms"] > 0
    assert timing["result_validation_ms"] > 0
    assert timing["spot_check_samples"] == 0
    assert timing["sqlite_tile_write_samples"] == (64 if mode == "fixed" else 0)
    assert (timing["sqlite_tile_write_ms"] > 0) == (mode == "fixed")
    assert sum(timing[stage] for stage in (
        "protocol_decode_ms", "result_validation_ms", "spot_check_ms", "sqlite_tile_write_ms",
    )) <= timing["result_processing_ms"]
    if mode == "fixed":
        probe.engine = EngineService(store=probe.JobStore(path))
        probe.engine.restore_latest()
    history = session.get("/benchmark/history").json()
    assert history["persistent"] == (mode == "fixed")
    saved, = history["runs"]
    assert saved["report"]["initial_workers"] == [wid]
    assert saved["report"]["sha256"] == status["report"]["sha256"]
    assert saved["elapsed_seconds"] == status["elapsed_seconds"]
    assert saved["connected_workers"] == 1
    assert saved["workers"][0]["timing"] == timing
    assert probe.HOST_TOKEN not in json.dumps(saved)
    subprocess.run(
        ["node", "--input-type=module", "-e",
         "import {checkSnapshots} from './tests/js/host-harness.mjs';"
         "import {readFileSync} from 'node:fs';"
         "await checkSnapshots(JSON.parse(readFileSync(0, 'utf8')));"],
        input=json.dumps([running, status]), text=True, check=True, timeout=15
    )
    assert sizes == [4] * 16 if mode == "fixed" else sizes[0] == 1


def test_batch_sizing():
    scheduler = probe.BatchScheduler("adaptive")
    assert scheduler.limit("fast", 100, 2) == 1
    scheduler.observe("fast", 4, 0.02)
    scheduler.observe("slow", 1, 0.08)
    assert scheduler.limit("fast", 100, 2) == 4
    assert scheduler.limit("slow", 100, 2) == 1
    assert scheduler.limit("fast", 3, 2) == 2


def test_next_run_reuses_worker_with_fresh_counters(session):
    url = "/benchmark/start?size=64&iterations=1&next_run=true"
    with session.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        wid = join(ws, probe.JOIN_TOKEN)["payload"]["worker_id"]
        first = session.post(url).json()
        assert session.post(url).status_code == 409
        task = request_task(ws, wid)["payload"]
        ids = {key: task[key] for key in probe.TASK_IDS}
        ws.send_json(probe.message("task.result", **ids, iterations=[1]*4096, compute_ms=1))
        assert ws.receive_json()["payload"]["status"] == "committed"
        assert session.get("/benchmark/status").json()["workers"][0]["completed_tasks"] == 1

        second = session.post(url + "&scheduling=fixed").json()
        assert second["job_id"] != first["job_id"]
        status = session.get("/benchmark/status").json()
        assert status["workers"][0]["worker_id"] == wid
        assert status["workers"][0]["peer"] == "host"
        assert status["workers"][0]["completed_tasks"] == 0
        assert status["report"]["committed_pixels"] == 0
        batch = request_task(ws, wid)
        assert len(batch) == 1
        assert batch[0]["payload"]["job_id"] == second["job_id"]


def test_disconnect_returns_all_batch_tiles_to_queue(session):
    with session.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        wid = join(ws, probe.JOIN_TOKEN)["payload"]["worker_id"]
        url = "/benchmark/start?size=128&scheduling=fixed"
        assert session.post(url).json()["total_tasks"] == 4
        first = request_task(ws, wid)
        assert len(first) == 4
        ws.send_json(probe.message("worker.leave", worker_id=wid))
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()

    with session.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        wid = join(ws, probe.JOIN_TOKEN)["payload"]["worker_id"]
        second = request_task(ws, wid)
        assert len(second) == 4
        for original, retry in zip(first, second):
            original, retry = original["payload"], retry["payload"]
            assert original["task_id"] == retry["task_id"]
            assert original["attempt_id"] != retry["attempt_id"]

        # Return the wrong attempt for the last tile. Reject the array before
        # committing any earlier tile.
        results = []
        for item in second:
            task = item["payload"]
            ids = {key: task[key] for key in probe.TASK_IDS}
            results.append(probe.message("task.result", **ids, iterations=[0]*4096, compute_ms=1))
        results[-1]["payload"]["attempt_id"] = first[-1]["payload"]["attempt_id"]
        ws.send_json(results)
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    assert session.get("/benchmark/status").json()["job"]["committed_tasks"] == 0


def test_host_console_pairing_and_controls(session):
    assert "Live host console" in session.get("/host").text
    with TestClient(probe.app, client=("192.0.2.5", 1234)) as remote:
        assert remote.get("/host").status_code == 403
    assert session.post("/benchmark/session?address=8.8.8.8").status_code == 400
    details = session.post("/benchmark/session?address=192.168.1.2").json()
    assert details["url"].startswith("http://192.168.1.2")
    assert details["url"].endswith("#join=" + probe.JOIN_TOKEN)
    qr = session.post("/benchmark/qr?address=192.168.1.2")
    assert qr.status_code == 200 and qr.headers["content-type"] == "image/svg+xml"
    assert b"<svg" in qr.content
    assert session.post("/benchmark/control/pause").status_code == 409
    with session.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        wid = join(ws, probe.JOIN_TOKEN)["payload"]["worker_id"]
        assert session.post("/benchmark/start?size=128").status_code == 200
        assert session.post("/benchmark/control/pause").json()["paused"]
        assert request_task(ws, wid)["type"] == "worker.idle"
        assert not session.post("/benchmark/control/resume").json()["paused"]
        assert session.get("/benchmark/status").json()["report"]["was_paused"]
        assert request_task(ws, wid)["type"] == "task.assign"
        assert session.post("/benchmark/control/cancel").json()["status"] == "cancelled"
        with pytest.raises(WebSocketDisconnect) as disconnected:
            ws.receive_json()
        assert disconnected.value.code == 1000


def test_monte_carlo_matches_independent_reference(session):
    from benchmarks.local_cluster import compute, WORKER

    with session.websocket_connect("/ws/worker", headers=HEADERS) as ws:
        ws.send_json(probe.message("worker.hello", join_token=probe.JOIN_TOKEN,
                                  slots=1, kernels=["monte-carlo.v1"]))
        wid = ws.receive_json()["payload"]["worker_id"]
        assert session.post("/benchmark/start?size=64&iterations=64&kernel=monte-carlo.v1").status_code == 200
        task = request_task(ws, wid)["payload"]
        assert probe.validator.full.is_valid(probe.message("task.assign", **task))
        with subprocess.Popen(["node", str(WORKER)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as process:
            try:
                result = compute(process, {**task["input"], "kernel": task["kernel"]})
            finally:
                process.terminate()
        result.update({key: task[key] for key in probe.TASK_IDS})
        ws.send_json(probe.message("task.result", **result))
        assert ws.receive_json()["payload"]["status"] == "committed"
        status = session.get("/benchmark/status").json()
        timing = status["workers"][0]["timing"]
        assert timing["completed_dispatches"] == timing["compute_samples"] == 1
        assert timing["reported_compute_ms"] == result["compute_ms"]
        assert timing["between_assignments_samples"] == 0
        assert timing["in_flight_ms"] == pytest.approx(
            timing["reported_compute_ms"] + timing["non_compute_in_flight_ms"]
        )

        next_url = "/benchmark/start?size=64&iterations=64&kernel=monte-carlo.v1&next_run=true"
        assert session.post(next_url).status_code == 200
        task = request_task(ws, wid)["payload"]
        result.update({key: task[key] for key in probe.TASK_IDS}, compute_ms=0)
        ws.send_json(probe.message("task.result", **result))
        assert ws.receive_json()["payload"]["status"] == "committed"
        next_timing = session.get("/benchmark/status").json()["workers"][0]["timing"]
        assert next_timing["completed_dispatches"] == 1
        assert next_timing["between_assignments_samples"] == 0
    report = status["report"]
    assert report["matches_reference"]
    assert report["estimate_pi"] == 3.1412506103515625


def test_remote_disabled_and_isolated(session, monkeypatch):
    from benchmarks.relay import app
    from benchmarks.remote import bridge_url

    monkeypatch.delenv("SWARM_RELAY_KEY", raising=False)
    assert session.post("/benchmark/remote").status_code == 503
    assert session.post("/benchmark/remote", headers={"x-host-token": "bad"}).status_code == 403
    with pytest.raises(ValueError):
        bridge_url("http://example.org")
    with TestClient(app) as relay:
        assert relay.get("/host").status_code == 404
        assert relay.get("/benchmark/status").status_code == 404
        with pytest.raises(WebSocketDisconnect):
            with relay.websocket_connect("/bridge"):
                pass


@pytest.fixture
def relay_origin(session, monkeypatch, request, tmp_path):
    import socket
    import threading
    import time
    import uvicorn
    from benchmarks import relay

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    tls = getattr(request, "param", "plain")
    options = {}
    if tls != "plain":
        import os
        from pathlib import Path
        import shutil
        import sys

        cert = tmp_path / "relay.pem"
        key = tmp_path / "key.pem"
        openssl = shutil.which("openssl") or (next((str(Path(r) / "Git/usr/bin/openssl.exe") for r in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")) if r and (Path(r) / "Git/usr/bin/openssl.exe").is_file()), None) if sys.platform == "win32" else None)
        if sys.platform == "win32" and shutil.which("pwsh"):
            command = ["pwsh", "-NoProfile", "-NonInteractive", "-Command", """
                $ErrorActionPreference = "Stop"
                $rsa = [System.Security.Cryptography.RSA]::Create(2048)
                $req = [System.Security.Cryptography.X509Certificates.CertificateRequest]::new(
                    "CN=127.0.0.1", $rsa, [System.Security.Cryptography.HashAlgorithmName]::SHA256,
                    [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
                $san = [System.Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder]::new()
                $san.AddDnsName("localhost")
                $san.AddIpAddress([System.Net.IPAddress]::Loopback)
                $req.CertificateExtensions.Add($san.Build())
                $req.CertificateExtensions.Add([System.Security.Cryptography.X509Certificates.X509BasicConstraintsExtension]::new($true,$false,0,$true))
                $now = [DateTimeOffset]::UtcNow
                $crt = $req.CreateSelfSigned($now.AddMinutes(-1), $now.AddDays(1))
                Set-Content relay.pem $crt.ExportCertificatePem() -Encoding ascii
                Set-Content key.pem $rsa.ExportPkcs8PrivateKeyPem() -Encoding ascii
            """]
        elif openssl:
            command = [
                openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost",
                "-keyout", str(key), "-out", str(cert),
            ]
        else:
            pytest.skip("OpenSSL or PowerShell 7 required for the WSS rehearsal")
        subprocess.run(command, cwd=tmp_path, check=True, timeout=20)
        options = {"ssl_certfile": str(cert), "ssl_keyfile": str(key)}
        monkeypatch.delenv("SSLKEYLOGFILE", raising=False)
        import ssl
        from functools import partial
        from benchmarks import remote
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        if tls == "trusted":
            context.load_verify_locations(cafile=str(cert))
        if tls == "trusted":
            # Prove the generated certificate and hostname match independently of
            # local HTTPS inspection. Neither context changes system trust.
            server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_ctx.load_cert_chain(cert, key)
            incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
            client_tls = context.wrap_bio(incoming, outgoing, server_hostname="localhost")
            server_tls = server_ctx.wrap_bio(outgoing, incoming, server_side=True)
            for _ in range(10):
                for endpoint in (client_tls, server_tls):
                    try:
                        endpoint.do_handshake()
                    except ssl.SSLWantReadError:
                        pass
                if client_tls.version() and server_tls.version():
                    break
            assert client_tls.getpeercert() and server_tls.version()
        monkeypatch.setattr(remote, "connect", partial(remote.connect, ssl=context))
        from websockets.sync import client
        monkeypatch.setattr(client, "connect", partial(client.connect, ssl=context))
    scheme = "https" if options else "http"
    host = "localhost" if options else "127.0.0.1"
    origin = f"{scheme}://{host}:{listener.getsockname()[1]}"
    monkeypatch.setenv("SWARM_RELAY_ORIGIN", origin)
    monkeypatch.setenv("SWARM_RELAY_KEY", "ab" * 32)
    monkeypatch.setattr(probe, "remote_task", None)
    server = uvicorn.Server(uvicorn.Config(relay.app, log_level="error", ws="websockets-sansio", **options))
    thread = threading.Thread(target=server.run, kwargs={"sockets":[listener]}, daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            time.sleep(.01)
        assert server.started
        if tls == "trusted" and sys.platform == "win32":
            # Compare public certificates only. Never send a key or worker
            # credentials through a connection with a substituted certificate.
            observed = ssl.get_server_certificate((host, listener.getsockname()[1]), timeout=4)
            if ssl.PEM_cert_to_DER_cert(observed) != ssl.PEM_cert_to_DER_cert(cert.read_text()):
                pytest.skip("Windows loopback certificate substituted. Run trusted WSS in Linux CI.")
        yield origin
    finally:
        session.post("/benchmark/remote?revoke=true")
        server.should_exit = True
        thread.join(5)
        listener.close()


@pytest.mark.parametrize("relay_origin", ["untrusted"], indirect=True)
def test_untrusted_relay_rejected(session, relay_origin):
    response = session.post("/benchmark/remote")
    assert response.status_code == 503
    assert not session.get("/benchmark/status").json()["remote_active"]


@pytest.mark.parametrize("relay_origin", ["plain", "trusted"], indirect=True)
def test_relay_round_trip(session, relay_origin):
    from websockets.sync.client import connect
    from websockets.exceptions import ConnectionClosed
    from benchmarks.local_cluster import compute, WORKER
    origin = relay_origin
    response = session.post("/benchmark/remote")
    assert response.status_code == 200, response.text
    token = response.json()["url"].split("#join=")[1]
    assert 0 < session.get("/benchmark/status").json()["remote_join_seconds"] <= 900
    assert session.post("/benchmark/remote").status_code == 409
    endpoint = origin.replace("http", "ws", 1) + "/ws/worker"
    hello = json.dumps(probe.message("worker.hello", join_token=token, slots=1,
                                     kernels=["monte-carlo.v1"]))
    with connect(endpoint, origin=origin, proxy=None) as ws:
        ws.send(hello)
        wid = json.loads(ws.recv(timeout=4))["payload"]["worker_id"]
        with connect(endpoint, origin=origin, proxy=None) as replay:
            replay.send(hello)
            with pytest.raises(ConnectionClosed):
                replay.recv(timeout=4)
        assert session.post("/benchmark/start?size=64&iterations=64&kernel=monte-carlo.v1").is_success
        ws.send(json.dumps(probe.message("worker.ready", worker_id=wid, free_slots=1)))
        task = json.loads(ws.recv(timeout=4))["payload"]
        with subprocess.Popen(["node", str(WORKER)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as process:
            try:
                result = compute(process, {**task["input"], "kernel": task["kernel"]})
            finally:
                process.terminate()
        result.update({key:task[key] for key in probe.TASK_IDS})
        ws.send(json.dumps(probe.message("task.result", **result)))
        assert json.loads(ws.recv(timeout=4))["payload"]["status"] == "committed"
        status = session.get("/benchmark/status").json()
        assert status["remote_join_seconds"] is None
        assert status["workers"][0]["peer"] == "internet-1"
        assert status["report"]["matches_reference"]
        assert token not in json.dumps(status)
        assert session.post("/benchmark/remote?revoke=true").is_success
        with pytest.raises(ConnectionClosed):
            ws.recv(timeout=4)


def test_hybrid_disconnect_reassigns_unfinished_tile(session, relay_origin):
    import time
    from websockets.sync.client import connect
    from benchmarks.local_cluster import compute, WORKER

    link = session.post("/benchmark/remote").json()["url"]
    endpoint = relay_origin.replace("http:", "ws:") + "/ws/worker"
    with session.websocket_connect("/ws/worker", headers=HEADERS) as local, subprocess.Popen(
        ["node", str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as process:
        def result(task):
            payload = compute(process, task["input"])
            payload.update({name:task[name] for name in probe.TASK_IDS})
            return probe.message("task.result", **payload)

        try:
            lid = join(local, probe.JOIN_TOKEN)["payload"]["worker_id"]
            with connect(endpoint, origin=relay_origin, proxy=None) as remote:
                remote.send(json.dumps(probe.message("worker.hello", slots=1,
                    kernels=[KERNEL], join_token=link.split("#join=")[1])))
                rid = json.loads(remote.recv(timeout=4))["payload"]["worker_id"]
                assert session.post("/benchmark/start?size=512&iterations=1024&expected_workers=2").is_success
                ready = json.dumps(probe.message("worker.ready", worker_id=rid, free_slots=1))
                remote.send(ready)
                first = json.loads(remote.recv(timeout=4))["payload"]
                remote.send(json.dumps(result(first)))
                assert json.loads(remote.recv(timeout=4))["payload"]["status"] == "committed"
                remote.send(ready)
                lost = json.loads(remote.recv(timeout=4))["payload"]
            for _ in range(100):
                if session.get("/benchmark/status").json()["connected_workers"] == 1:
                    break
                time.sleep(.02)
            assert session.get("/benchmark/status").json()["connected_workers"] == 1
            completed = {first["task_id"]}
            for _ in range(63):
                task = request_task(local, lid)["payload"]
                assert task["task_id"] not in completed
                if task["task_id"] == lost["task_id"]:
                    assert task["attempt_id"] != lost["attempt_id"]
                completed.add(task["task_id"])
                local.send_json(result(task))
                assert local.receive_json()["payload"]["status"] == "committed"
            assert lost["task_id"] in completed
            saved = session.get("/benchmark/history").json()["runs"][0]
            assert saved["report"]["matches_reference"]
            assert saved["report"]["internet_contributed"] and saved["report"]["host_contributed"]
            assert saved["report"]["committed_pixels"] == 512**2
            assert saved["report"]["remote_contributing_addresses"] == 0
        finally:
            process.terminate()


def test_relay_http_health(relay_origin):
    from http.client import HTTPConnection
    from urllib.parse import urlsplit

    connection = HTTPConnection(urlsplit(relay_origin).netloc, timeout=3)
    try:
        connection.request("GET", "/healthz")
        response = connection.getresponse()
        assert response.status == 200
        assert json.loads(response.read()) == {"status": "ok"}
    finally:
        connection.close()


def test_adaptive_relay_balances_round_trips_and_tail():
    scheduler = probe.BatchScheduler("adaptive")
    scheduler.observe("lan", 1, .120)
    scheduler.observe("remote", 1, .120, relay_compute=.010)
    assert scheduler.limit("lan", 64, 2) == 1
    assert scheduler.limit("remote", 64, 2) == 4
    assert scheduler.limit("remote", 8, 2) == 1
    assert scheduler.limit("remote", 4, 1) == 4
    scheduler.observe("slow", 1, .500, relay_compute=.200)
    assert scheduler.limit("slow", 64, 2) == 1
    scheduler.observe("remote", 1, .120, relay_compute=.500)
    assert scheduler.limit("remote", 64, 2) == 1
    assert "remote" not in scheduler.relay_timings
    for mode, limit in [("single", 1), ("fixed", 4)]:
        scheduler = probe.BatchScheduler(mode)
        scheduler.observe("remote", 1, .120, relay_compute=.010)
        assert scheduler.limit("remote", 64, 2) == limit


def test_adaptive_relay_batches_match_reference(session, relay_origin):
    from websockets.sync.client import connect
    from benchmarks.local_cluster import compute, WORKER

    token = session.post("/benchmark/remote").json()["url"].split("#join=")[1]
    endpoint = relay_origin.replace("http:", "ws:") + "/ws/worker"
    with connect(endpoint, origin=relay_origin, proxy=None) as worker, subprocess.Popen(
        ["node", str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as process:
        try:
            worker.send(json.dumps(probe.message("worker.hello", slots=1,
                kernels=[KERNEL], join_token=token)))
            wid = json.loads(worker.recv(timeout=4))["payload"]["worker_id"]
            assert session.post("/benchmark/start?size=512&iterations=1024&scheduling=adaptive").is_success
            sizes = []
            while sum(sizes) < 64:
                worker.send(json.dumps(probe.message("worker.ready", worker_id=wid, free_slots=1)))
                tasks = json.loads(worker.recv(timeout=4))
                assert isinstance(tasks, list) and 1 <= len(tasks) <= 4
                sizes.append(len(tasks))
                results = []
                for assignment in tasks:
                    task = assignment["payload"]
                    payload = compute(process, task["input"])
                    payload.update({key:task[key] for key in probe.TASK_IDS})
                    results.append(probe.message("task.result", **payload))
                worker.send(json.dumps(results))
                acks = json.loads(worker.recv(timeout=4))
                assert len(acks) == len(results)
                assert all(ack["payload"]["status"] == "committed" for ack in acks)
            saved = session.get("/benchmark/history").json()["runs"][0]
            assert sizes[0] == 1 and sum(sizes) == 64
            assert saved["report"]["matches_reference"]
            stats = saved["workers"][0]
            assert stats["last_batch_size"] == sizes[-1]
            assert stats["batch_overhead_ms"] >= 0
            assert stats["compute_ms_per_tile"] >= 0
        finally:
            process.terminate()


def test_address_detection_is_private_and_authenticated(session, monkeypatch):
    monkeypatch.setattr(probe, "local_addresses", lambda: ["192.168.1.4"])
    assert session.get("/benchmark/addresses", headers={"x-host-token":"wrong"}).status_code == 403
    assert session.get("/benchmark/addresses").json() == {"addresses":["192.168.1.4"]}
    for address in ("127.0.0.1", "169.254.1.1", "0.0.0.0", "192.0.2.4", "255.255.255.255"):
        assert session.post("/benchmark/session", params={"address":address}).status_code == 400


def test_old_pairing_version_cannot_generate_another_codes_qr(session, monkeypatch):
    for key in ("JOIN_VERSION", "JOIN_TOKEN", "JOIN_EXPIRES"):
        monkeypatch.setattr(probe, key, getattr(probe, key))
    args = {"address":"192.168.1.5"}
    first = session.post("/benchmark/session", params=args).json()
    second = session.post("/benchmark/session", params={**args, "rotate":True}).json()
    assert first["version"] != second["version"]
    assert session.post("/benchmark/qr", params={**args,"version":first["version"]}).status_code == 409
    assert session.post("/benchmark/qr", params={**args,"version":second["version"]}).status_code == 200
    status = session.get("/benchmark/status").json()
    assert status["pairing_version"] == second["version"]
    assert 0 < status["pairing_seconds"] <= 900
    assert probe.JOIN_TOKEN not in json.dumps(status)


def test_remote_configuration_feedback_excludes_credentials(session, monkeypatch):
    monkeypatch.setenv("SWARM_RELAY_ORIGIN", "http://relay.example.org")
    monkeypatch.setenv("SWARM_RELAY_KEY", "ab" * 32)
    status = session.get("/benchmark/status").json()
    assert not status["remote_available"] and "HTTPS" in status["remote_issue"]
    monkeypatch.setenv("SWARM_RELAY_ORIGIN", "https://relay.example.org")
    monkeypatch.setenv("SWARM_RELAY_KEY", "invalid-private-setting")
    response = session.get("/benchmark/status")
    assert "invalid-private-setting" not in response.text
    assert not response.json()["remote_available"]
    assert session.post("/benchmark/remote").status_code == 503
    monkeypatch.setenv("SWARM_RELAY_KEY", "ab" * 32)
    response = session.get("/benchmark/status")
    assert response.json()["remote_available"] and response.json()["remote_issue"] is None
    assert "ab" * 32 not in response.text


def test_launch_local_once_and_expiry(monkeypatch):
    monkeypatch.setattr(probe, "launch_ticket", None)
    origin = "http://127.0.0.1:8001"
    url = probe.issue_launch_url(8001)
    assert url.startswith(origin + "/host#launch=")
    assert probe.HOST_TOKEN not in url
    headers = {"origin":origin, "x-launch-code":url.split("#launch=")[1]}
    path = "/benchmark/launch"
    with TestClient(probe.app, base_url=origin, client=("192.168.1.5", 5000)) as phone:
        assert phone.post(path, headers=headers).status_code == 403
    with TestClient(probe.app, base_url=origin, client=("127.0.0.1", 5000)) as host:
        assert host.post(path).status_code == 403
        for bad in ({"origin":"https://example.org"}, {"host":"localhost:8001"}, {"x-launch-code":"wrong"}):
            assert host.post(path, headers={**headers, **bad}).status_code == 403
        response = host.post(path, headers=headers)
        assert response.text == probe.HOST_TOKEN
        assert response.headers["cache-control"] == "no-store"
        assert host.post(path, headers=headers).status_code == 403
        assert host.get("/benchmark/status", headers={"x-host-token":response.text}).is_success
        code = probe.issue_launch_url(8001).split("#launch=")[1]
        probe.launch_ticket = (origin, 0, code)
        assert host.post(path, headers={**headers,"x-launch-code":code}).status_code == 403
        assert probe.launch_ticket is None


def test_launcher_opens_after_bind(monkeypatch):
    import asyncio
    import socket
    from benchmarks import launch

    monkeypatch.setattr(probe, "launch_ticket", None)
    opened = []
    def capture(url):
        assert server.started
        opened.append(url)
        return True

    monkeypatch.setattr(launch.webbrowser, "open_new_tab", capture)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = launch.uvicorn.Config(probe.app, port=port, log_level="error", ws="websockets-sansio")
        server = launch.DesktopServer(config)

        async def run():
            config.load()
            server.lifespan = config.lifespan_class(config)
            await server.startup(sockets=[sock])
            await server.shutdown()

        asyncio.run(run())
        assert len(opened) == 1
        assert opened[0].startswith(f"http://127.0.0.1:{port}/host#launch=")


def test_participant_group_and_automatic_start_persist_between_jobs(session):
    assert session.get("/worker-capacity").json()["available"] == 4
    assert session.post("/benchmark/start?expected_workers=0").status_code == 409
    with session.websocket_connect("/ws/worker", headers=HEADERS) as first, \
            session.websocket_connect("/ws/worker", headers=HEADERS) as second:
        for worker in (first, second):
            worker.send_json(probe.message("worker.hello", join_token=probe.JOIN_TOKEN,
                slots=1, kernels=[KERNEL], participant_nonce="ab" * 16))
            assert worker.receive_json()["type"] == "worker.accepted"
        assert session.get("/worker-capacity").json()["available"] == 2
        before = session.get("/benchmark/status").json()["workers"]
        assert len({w["participant_id"] for w in before}) == 1
        assert len({w["worker_id"] for w in before}) == 2

        worker_ids = {worker["worker_id"] for worker in before}
        for run in range(2):
            start = session.post(
                "/benchmark/start?expected_workers=0&size=128&iterations=8"
                + ("&next_run=true" if run else "")
            )
            assert start.is_success
            job_id = start.json()["job_id"]
            assert session.get("/worker-capacity").json()["available"] == 2

            workers = ((first, before[0]["worker_id"]),
                       (second, before[1]["worker_id"]))
            while session.get("/benchmark/status").json()["job"]["status"] != "completed":
                for ws, worker_id in workers:
                    status = session.get("/benchmark/status").json()
                    if status["job"]["status"] == "completed":
                        break
                    response = request_task(ws, worker_id)
                    if response["type"] == "worker.idle":
                        continue
                    task = response["payload"]
                    payload = {key: task[key] for key in probe.TASK_IDS}
                    payload.update(
                        iterations=[1] * (task["input"]["width"] * task["input"]["height"]),
                        compute_ms=1,
                    )
                    ws.send_json(probe.message("task.result", **payload))
                    assert ws.receive_json()["payload"]["status"] == "committed"

            completed = session.get("/benchmark/status").json()
            assert completed["job"]["job_id"] == job_id
            assert completed["job"]["committed_tasks"] == 4
            assert completed["report"]["committed_pixels"] == 128 * 128
            assert {row["worker_id"] for row in completed["workers"]} == worker_ids
            assert {row["participant_id"] for row in completed["workers"]} == {
                before[0]["participant_id"]
            }
            assert sum(row["completed_tasks"] for row in completed["workers"]) == 4
