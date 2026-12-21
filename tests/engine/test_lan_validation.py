import json
from copy import deepcopy
from pathlib import Path

import pytest

from jsonschema import Draft202012Validator, ValidationError
from benchmarks.lan_validation import LanMessageValidator


schema = json.loads(
    Path("packages/protocol/worker-message.schema.json")
    .read_text(encoding="utf-8")
)

original = Draft202012Validator(schema)
optimized = LanMessageValidator(schema)


def valid_message():
    return {
        "v": 1,
        "type": "task.result",
        "payload": {
            "job_id": "job-1",
            "task_id": "task-1",
            "attempt_id": "attempt-1",
            "iterations": [0, 1, 2048, 4096],
            "compute_ms": 10.0
        }
    }


@pytest.mark.parametrize("pixels", [
    [0],
    [4096],
    list(range(4096)),
    [],
    [0] * 4097,
    [-1],
    [4097],
    [True],
    [False],
    ["123"],
    [None],
    [1.5],
    [1.0],
    "invalid",
    None,
    {}
])
def test_pixel_validation_equivalence(pixels):
    message = valid_message()
    message["payload"]["iterations"] = pixels

    expected = original.is_valid(message)

    try:
        optimized.validate(message)
        actual = True
    except ValidationError:
        actual = False

    assert actual == expected


@pytest.mark.parametrize("case", [
    "missing_job_id",
    "extra_payload_field",
    "extra_message_field",
    "invalid_version",
    "negative_compute_time",
    "missing_iterations",
    "invalid_type"
])
def test_message_validation_equivalence(case):
    message = valid_message()

    if case == "missing_job_id":
        del message["payload"]["job_id"]

    elif case == "extra_payload_field":
        message["payload"]["unexpected"] = True

    elif case == "extra_message_field":
        message["unexpected"] = True

    elif case == "invalid_version":
        message["v"] = 2

    elif case == "negative_compute_time":
        message["payload"]["compute_ms"] = -1

    elif case == "missing_iterations":
        del message["payload"]["iterations"]

    elif case == "invalid_type":
        message["type"] = "unknown"

    assert not original.is_valid(message)

    with pytest.raises(ValidationError):
        optimized.validate(message)


def test_valid_result():
    optimized.validate(valid_message())


def test_fast_path_enabled():
    assert optimized.fast is not None
