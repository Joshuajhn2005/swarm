"""Versioned binary WebSocket frame codec (SWB1) and protocol helpers."""

from array import array
import json
import math
import struct
import sys

MAGIC = b"SWB1"
HEADER_STRUCT = struct.Struct("<4sBBH")
KIND_TASK_RESULT = 1
KIND_BATCH_RESULT = 2
DTYPE_UINT16 = 1
DTYPE_UINT8 = 2
MAX_BINARY_FRAME_BYTES = 1_048_576
MAX_HEADER_BYTES = 16_384
MAX_VALUES_PER_TILE = 16_384  # supports up to 64x64x4 RGBA


class BinaryProtocolError(ValueError):
    """Raised on malformed, oversized, or unsupported SWB1 binary frames."""


def encode_result_frame(
    items: list[dict],
    *,
    dtype: int = DTYPE_UINT16,
    batch: bool = False,
) -> bytes:
    """Encode one or more task results into a compact SWB1 binary WebSocket frame."""
    if dtype not in (DTYPE_UINT16, DTYPE_UINT8):
        raise BinaryProtocolError("Unsupported binary dtype")
    if not items or len(items) > 4:
        raise BinaryProtocolError("Batch item count must be 1..4")
    if not batch and len(items) != 1:
        raise BinaryProtocolError("Single task frame requires exactly one item")

    meta_items = []
    payload_chunks = []
    for item in items:
        values = item["values"]
        count = len(values)
        meta = {
            "job_id": item["job_id"],
            "task_id": item["task_id"],
            "attempt_id": item["attempt_id"],
            "compute_ms": float(item["compute_ms"]),
            "count": count,
        }
        if item.get("backend") is not None:
            meta["backend"] = item["backend"]
        meta_items.append(meta)
        if dtype == DTYPE_UINT16:
            arr = array("H", values)
            if sys.byteorder != "little":
                arr.byteswap()
            payload_chunks.append(arr.tobytes())
        else:
            payload_chunks.append(bytes(values))

    header_obj = {"items": meta_items} if batch else meta_items[0]
    header_bytes = json.dumps(header_obj, separators=(",", ":")).encode("utf-8")
    if len(header_bytes) > MAX_HEADER_BYTES:
        raise BinaryProtocolError("Binary frame header too large")

    kind = KIND_BATCH_RESULT if batch else KIND_TASK_RESULT
    frame = HEADER_STRUCT.pack(MAGIC, kind, dtype, len(header_bytes)) + header_bytes + b"".join(payload_chunks)
    if len(frame) > MAX_BINARY_FRAME_BYTES:
        raise BinaryProtocolError("Binary frame exceeds 1 MiB limit")
    return frame


def _valid_id(value) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 128


def _valid_meta(meta: dict) -> dict:
    if not isinstance(meta, dict):
        raise BinaryProtocolError("Metadata entry must be an object")
    required = {"job_id", "task_id", "attempt_id", "compute_ms", "count"}
    allowed = required | {"backend"}
    if not required.issubset(meta) or not set(meta).issubset(allowed):
        raise BinaryProtocolError("Invalid metadata fields")
    if not (_valid_id(meta["job_id"]) and _valid_id(meta["task_id"]) and _valid_id(meta["attempt_id"])):
        raise BinaryProtocolError("Invalid task identifiers in binary header")
    compute_ms = meta["compute_ms"]
    if isinstance(compute_ms, bool) or not isinstance(compute_ms, (int, float)) or not math.isfinite(compute_ms) or compute_ms < 0:
        raise BinaryProtocolError("Invalid compute_ms")
    count = meta["count"]
    if type(count) is not int or not 1 <= count <= MAX_VALUES_PER_TILE:
        raise BinaryProtocolError("Invalid value count")
    backend = meta.get("backend")
    if backend is not None and backend not in ("cpu", "webgpu"):
        raise BinaryProtocolError("Invalid backend")
    return meta


def decode_result_frame(frame: bytes) -> tuple[bool, list[dict]]:
    """Decode and validate an SWB1 binary frame into (is_batch, task.result payloads)."""
    if not isinstance(frame, (bytes, bytearray, memoryview)):
        raise BinaryProtocolError("Expected bytes")
    view = memoryview(frame)
    if len(view) < HEADER_STRUCT.size or len(view) > MAX_BINARY_FRAME_BYTES:
        raise BinaryProtocolError("Binary frame size out of bounds")
    magic, kind, dtype, header_len = HEADER_STRUCT.unpack_from(view, 0)
    if magic != MAGIC:
        raise BinaryProtocolError("Invalid SWB1 magic header")
    if kind not in (KIND_TASK_RESULT, KIND_BATCH_RESULT):
        raise BinaryProtocolError("Unsupported SWB1 frame kind")
    if dtype not in (DTYPE_UINT16, DTYPE_UINT8):
        raise BinaryProtocolError("Unsupported SWB1 dtype")
    if header_len == 0 or header_len > MAX_HEADER_BYTES or HEADER_STRUCT.size + header_len > len(view):
        raise BinaryProtocolError("Invalid SWB1 header length")

    try:
        header = json.loads(bytes(view[HEADER_STRUCT.size:HEADER_STRUCT.size + header_len]).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BinaryProtocolError("Malformed SWB1 JSON header") from exc

    is_batch = kind == KIND_BATCH_RESULT
    if is_batch:
        if not isinstance(header, dict) or set(header) != {"items"} or not isinstance(header["items"], list):
            raise BinaryProtocolError("Malformed SWB1 batch header")
        if not 1 <= len(header["items"]) <= 4:
            raise BinaryProtocolError("SWB1 batch length out of range")
        metas = [_valid_meta(item) for item in header["items"]]
    else:
        metas = [_valid_meta(header)]

    item_size = 2 if dtype == DTYPE_UINT16 else 1
    expected_bytes = sum(m["count"] for m in metas) * item_size
    data_view = view[HEADER_STRUCT.size + header_len:]
    if len(data_view) != expected_bytes:
        raise BinaryProtocolError("SWB1 payload byte length mismatch")

    results = []
    offset = 0
    for meta in metas:
        count = meta["count"]
        byte_len = count * item_size
        chunk = data_view[offset:offset + byte_len]
        offset += byte_len
        if dtype == DTYPE_UINT16:
            arr = array("H")
            arr.frombytes(chunk)
            if sys.byteorder != "little":
                arr.byteswap()
            values = arr.tolist()
        else:
            values = list(chunk)
        payload = {
            "job_id": meta["job_id"],
            "task_id": meta["task_id"],
            "attempt_id": meta["attempt_id"],
            "iterations": values,
            "compute_ms": meta["compute_ms"],
        }
        if "backend" in meta:
            payload["backend"] = meta["backend"]
        results.append({"v": 1, "type": "task.result", "payload": payload})
    return is_batch, results
