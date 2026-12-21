"""Bounded benchmark comparing JSON v1 task.result vs SWB1 binary result framing."""

import json
from pathlib import Path
import time

from apps.coordinator.engine.protocol import (
    DTYPE_UINT16,
    DTYPE_UINT8,
    decode_result_frame,
    encode_result_frame,
)
from benchmarks.lan_validation import LanMessageValidator

ROOT = Path(__file__).resolve().parents[1]


def measure_payload(values: list[int], *, dtype: int, iterations: int = 200) -> dict:
    schema = json.loads((ROOT / "packages/protocol/worker-message.schema.json").read_text(encoding="utf-8"))
    validator = LanMessageValidator(schema)

    json_msg = {
        "v": 1,
        "type": "task.result",
        "payload": {
            "job_id": "job-bench-001",
            "task_id": "job-bench-001:0:0",
            "attempt_id": "att-bench-001",
            "iterations": values,
            "compute_ms": 4.2,
            "backend": "cpu",
        },
    }

    t0 = time.perf_counter()
    for _ in range(iterations):
        encoded_json = json.dumps(json_msg).encode("utf-8")
    t_json_enc = (time.perf_counter() - t0) / iterations * 1000.0

    t0 = time.perf_counter()
    for _ in range(iterations):
        decoded = json.loads(encoded_json.decode("utf-8"))
        validator.validate(decoded)
    t_json_dec = (time.perf_counter() - t0) / iterations * 1000.0

    item = {
        "job_id": "job-bench-001",
        "task_id": "job-bench-001:0:0",
        "attempt_id": "att-bench-001",
        "values": values,
        "compute_ms": 4.2,
        "backend": "cpu",
    }

    t0 = time.perf_counter()
    for _ in range(iterations):
        encoded_bin = encode_result_frame([item], dtype=dtype, batch=False)
    t_bin_enc = (time.perf_counter() - t0) / iterations * 1000.0

    t0 = time.perf_counter()
    for _ in range(iterations):
        decode_result_frame(encoded_bin)
    t_bin_dec = (time.perf_counter() - t0) / iterations * 1000.0

    return {
        "elements": len(values),
        "json_bytes": len(encoded_json),
        "binary_bytes": len(encoded_bin),
        "size_reduction_ratio": round(len(encoded_json) / len(encoded_bin), 2),
        "json_encode_ms": round(t_json_enc, 4),
        "json_decode_validate_ms": round(t_json_dec, 4),
        "binary_encode_ms": round(t_bin_enc, 4),
        "binary_decode_validate_ms": round(t_bin_dec, 4),
        "decode_speedup": round(t_json_dec / max(t_bin_dec, 1e-6), 2),
    }


def main():
    u16 = measure_payload([i % 4097 for i in range(4096)], dtype=DTYPE_UINT16)
    u8 = measure_payload([i % 256 for i in range(4096)], dtype=DTYPE_UINT8)
    print(json.dumps({"uint16_tile": u16, "uint8_tile": u8}, indent=2))


if __name__ == "__main__":
    main()
