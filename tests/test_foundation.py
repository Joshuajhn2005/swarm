import json
from pathlib import Path
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from apps.coordinator.main import app
from apps.coordinator.engine.leases import LeaseQueue

ROOT = Path(__file__).resolve().parents[1]

def test_protocol_fixtures():
    schema = json.loads((ROOT / "packages/protocol/worker-message.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    v = Draft202012Validator(schema)
    for msg in json.loads((ROOT / "packages/protocol/fixtures/session.json").read_text()):
        v.validate(msg)
    assert not v.is_valid({"v":1,"type":"worker.ready","payload":{"worker_id":"w1","free_slots":0}})

def test_lease_recovery_and_duplicate():
    q = LeaseQueue(["t"])
    a = q.claim("phone", 0, 5)
    assert q.claim("other", 4) is None
    b = q.claim("laptop", 5)
    assert a.attempt_id != b.attempt_id
    assert not q.commit(a, 6)
    assert q.commit(b, 6)
    assert not q.commit(b, 7)
    assert q.done == {"t"}

def test_local_routes():
    c = TestClient(app)
    assert c.get('/health').json()['distributed_execution'] is False
    for path in ['/reference/','/runtime/playground.html','/runtime/worker.mjs','/kernels/mandelbrot.mjs']:
        assert c.get(path).status_code == 200
