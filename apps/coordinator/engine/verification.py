"""Independent reference computation and deterministic spot-check verification."""

import atexit
import base64
import hashlib
import json
import math
import os
import queue
import random
import struct
import subprocess
import sys
import threading

REFERENCES = {
    (1024, 4096): "4b6465dfff25432cc821010096067902c5084da44d595866f8acb643ee59d52c",
    (512, 1024): "1c1f0a586762445472b3e91829b50981a33b015dd51aba10393bb95b189fde0a",
}

MONTE_CARLO_REFERENCES = {
    (64, 64): "25e54141dc89906c82c1c004b8bbebd31029836104410001b657d6f284be809b",
    (256, 1024): "536bab12c9aea79a8f1b16f920027235b065a81e77d7638f9f7a5338c072b058",
    (512, 1024): "c709e64588e997b10d0c96e35e2fb33c03c505f9b74e80051bb70e7ad48ab9cf",
    (1024, 4096): "efa9e74876b026dfe5a5268217f19925e3b592e55f73426394c94173f87f15d0",
}


CONVOLUTION_PRESETS = {
    "box_blur_3x3": {"kernel_size": 3, "weights": [1] * 9, "divisor": 9, "bias": 0},
    "gaussian_5x5": {
        "kernel_size": 5,
        "weights": [
            1, 4, 6, 4, 1,
            4, 16, 24, 16, 4,
            6, 24, 36, 24, 6,
            4, 16, 24, 16, 4,
            1, 4, 6, 4, 1,
        ],
        "divisor": 256,
        "bias": 0,
    },
    "sharpen_3x3": {"kernel_size": 3, "weights": [0, -1, 0, -1, 5, -1, 0, -1, 0], "divisor": 1, "bias": 0},
    "edge_laplacian_3x3": {
        "kernel_size": 3,
        "weights": [-1, -1, -1, -1, 8, -1, -1, -1, -1],
        "divisor": 1,
        "bias": 0,
    },
    "emboss_3x3": {"kernel_size": 3, "weights": [-2, -1, 0, -1, 1, 1, 0, 1, 2], "divisor": 1, "bias": 128},
    "sobel_x_3x3": {"kernel_size": 3, "weights": [-1, 0, 1, -2, 0, 2, -1, 0, 1], "divisor": 1, "bias": 128},
    "sobel_y_3x3": {"kernel_size": 3, "weights": [-1, -2, -1, 0, 0, 0, 1, 2, 1], "divisor": 1, "bias": 128},
}


def reference_mandelbrot_tile(tile: dict) -> list[int]:
    """Independent deterministic Mandelbrot tile implementation."""
    W = tile["image_width"]
    H = tile["image_height"]
    x0 = tile["x"]
    y0 = tile["y"]
    w = tile["width"]
    h = tile["height"]
    m = tile["max_iterations"]
    out = []
    for j in range(h):
        cy = -1.5 + 3.0 * (y0 + j + 0.5) / H
        for i in range(w):
            cx = -2.5 + 3.5 * (x0 + i + 0.5) / W
            a = 0.0
            b = 0.0
            n = 0
            while a * a + b * b <= 4.0 and n < m:
                a, b = a * a - b * b + cx, 2.0 * a * b + cy
                n += 1
            out.append(n)
    return out


def _xorshift32(value: int) -> int:
    value = (value ^ ((value << 13) & 0xFFFFFFFF)) & 0xFFFFFFFF
    value = (value ^ (value >> 17)) & 0xFFFFFFFF
    value = (value ^ ((value << 5) & 0xFFFFFFFF)) & 0xFFFFFFFF
    return value


def reference_monte_carlo_tile(tile: dict) -> list[int]:
    """Independent deterministic Monte Carlo pi tile implementation matching JS/WGSL."""
    W = tile["image_width"]
    x0 = tile["x"]
    y0 = tile["y"]
    w = tile["width"]
    h = tile["height"]
    samples = tile["max_iterations"]
    out = []
    for row in range(h):
        row_offset = (y0 + row) * W + x0
        for col in range(w):
            cell = row_offset + col
            state = ((cell + 1) * 0x9E3779B9) & 0xFFFFFFFF
            hits = 0
            for _ in range(samples):
                state = (state ^ ((state << 13) & 0xFFFFFFFF)) & 0xFFFFFFFF
                state = (state ^ (state >> 17)) & 0xFFFFFFFF
                state = (state ^ ((state << 5) & 0xFFFFFFFF)) & 0xFFFFFFFF
                a = state >> 16
                state = (state ^ ((state << 13) & 0xFFFFFFFF)) & 0xFFFFFFFF
                state = (state ^ (state >> 17)) & 0xFFFFFFFF
                state = (state ^ ((state << 5) & 0xFFFFFFFF)) & 0xFFFFFFFF
                b = state >> 16
                if a * a + b * b < 4294967296:
                    hits += 1
            out.append(hits)
    return out


def reference_convolution_tile(tile: dict) -> list[int]:
    """Independent deterministic 2D integer convolution over a clamped tile patch."""
    w = tile["width"]
    h = tile["height"]
    channels = tile["channels"]
    ksize = tile["kernel_size"]
    weights = tile["weights"]
    divisor = tile["divisor"]
    bias = tile["bias"]
    patch_w = w + ksize - 1
    patch = base64.b64decode(tile["patch_b64"])
    expected_len = patch_w * (h + ksize - 1) * channels
    if len(patch) != expected_len:
        raise ValueError("Invalid convolution patch length")
    radius = (ksize - 1) // 2
    out = bytearray(w * h * channels)
    for row in range(h):
        for col in range(w):
            dst_base = (row * w + col) * channels
            if channels == 1:
                acc = 0
                for ky in range(ksize):
                    src_row = (row + ky) * patch_w
                    w_row = ky * ksize
                    for kx in range(ksize):
                        acc += patch[src_row + col + kx] * weights[w_row + kx]
                # Truncation toward zero matches JS Math.trunc and WGSL i32 division.
                val = int(acc / divisor) + bias
                out[dst_base] = 0 if val < 0 else (255 if val > 255 else val)
            else:
                for ch in range(3):
                    acc = 0
                    for ky in range(ksize):
                        src_row = (row + ky) * patch_w
                        w_row = ky * ksize
                        for kx in range(ksize):
                            idx = (src_row + col + kx) * 4 + ch
                            acc += patch[idx] * weights[w_row + kx]
                    val = int(acc / divisor) + bias
                    out[dst_base + ch] = 0 if val < 0 else (255 if val > 255 else val)
                center_idx = ((row + radius) * patch_w + (col + radius)) * 4 + 3
                out[dst_base + 3] = patch[center_idx]
    return list(out)


def verify_tile(kernel: str, tile_input: dict, observed_values: list[int]) -> bool:
    """Recompute a single tile on the host and compare element-by-element."""
    if kernel == "mandelbrot.v1":
        expected = reference_mandelbrot_tile(tile_input)
    elif kernel == "monte-carlo.v1":
        expected = reference_monte_carlo_tile(tile_input)
    elif kernel == "convolution.v1":
        expected = reference_convolution_tile(tile_input)
    else:
        return False
    return list(observed_values) == expected


class VerifierUnavailableError(RuntimeError):
    """Raised when the isolated verifier subprocess hangs, crashes, or fails internally."""


def _default_verifier_timeout() -> float:
    raw = os.environ.get("SWARM_VERIFIER_TIMEOUT_S", "30.0")
    try:
        value = float(raw)
    except ValueError:
        return 30.0
    return value if math.isfinite(value) and value > 0 else 30.0


DEFAULT_VERIFIER_TIMEOUT_S = _default_verifier_timeout()

_VERIFIER_LOCK = threading.Lock()
_VERIFIER_PROC: subprocess.Popen[str] | None = None


def _kill_and_reap(proc: subprocess.Popen[str] | None) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=3)
    except Exception:
        return
    for stream in (proc.stdin, proc.stdout):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def shutdown_verifier() -> None:
    """Terminate the persistent spot-check subprocess if running."""
    global _VERIFIER_PROC
    with _VERIFIER_LOCK:
        proc = _VERIFIER_PROC
        _VERIFIER_PROC = None
    _kill_and_reap(proc)


atexit.register(shutdown_verifier)


def _exchange_with_deadline(proc: subprocess.Popen[str], payload: str, timeout: float) -> str:
    """Bound both pipe writes and response reads, including on Windows."""
    assert proc.stdin is not None and proc.stdout is not None
    stdin, stdout = proc.stdin, proc.stdout
    result: queue.Queue[str | BaseException] = queue.Queue(maxsize=1)

    def _exchange() -> None:
        try:
            stdin.write(payload)
            stdin.flush()
            result.put(stdout.readline())
        except BaseException as exc:
            result.put(exc)

    thread = threading.Thread(target=_exchange, daemon=True)
    thread.start()
    try:
        item = result.get(timeout=timeout)
    except queue.Empty as exc:
        raise VerifierUnavailableError(f"verifier timed out after {timeout:.3f}s") from exc
    if isinstance(item, BaseException):
        raise VerifierUnavailableError(f"verifier pipe failed: {item}") from item
    if not item:
        raise VerifierUnavailableError("verifier closed stdout unexpectedly")
    return item


def verify_tile_isolated(
    kernel: str,
    tile_input: dict,
    observed_values: list[int],
    *,
    timeout: float | None = None,
) -> bool:
    """Verify a tile in a separate Python process with a hard response deadline.

    Kills and clears the subprocess on timeout, crash, or malformed output and
    raises ``VerifierUnavailableError`` so the coordinator retries safely
    without blocking the event loop or penalizing a healthy contributor.
    """
    global _VERIFIER_PROC
    deadline_s = _default_verifier_timeout() if timeout is None else float(timeout)
    if not math.isfinite(deadline_s) or deadline_s <= 0:
        raise ValueError("verifier timeout must be finite and positive")
    payload = json.dumps({"kernel": kernel, "tile": tile_input, "values": list(observed_values)}) + "\n"
    with _VERIFIER_LOCK:
        if _VERIFIER_PROC is None or _VERIFIER_PROC.poll() is not None:
            _kill_and_reap(_VERIFIER_PROC)
            _VERIFIER_PROC = None
            try:
                _VERIFIER_PROC = subprocess.Popen(
                    [sys.executable, "-m", "apps.coordinator.engine.verify_worker"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    bufsize=1,
                )
            except Exception as exc:
                raise VerifierUnavailableError(f"failed to start verifier: {exc}") from exc
        proc = _VERIFIER_PROC
        try:
            line = _exchange_with_deadline(proc, payload, deadline_s)
            resp = json.loads(line)
            if not isinstance(resp, dict) or not isinstance(resp.get("ok"), bool):
                err = resp.get("error") if isinstance(resp, dict) else "invalid response"
                raise VerifierUnavailableError(f"verifier internal error: {err}")
            return resp["ok"]
        except VerifierUnavailableError:
            _kill_and_reap(proc)
            _VERIFIER_PROC = None
            raise
        except Exception as exc:
            _kill_and_reap(proc)
            _VERIFIER_PROC = None
            raise VerifierUnavailableError(f"verifier failed: {exc}") from exc


def should_spot_check(
    *,
    reliability_score: float,
    spot_check_passes: int,
    committed_count: int,
    sample_rate: float = 0.15,
    rng: random.Random | None = None,
) -> bool:
    """Select tiles for host spot-check verification, prioritizing new or lower-trust workers."""
    if spot_check_passes == 0:
        return True
    if reliability_score < 0.85:
        effective_rate = max(sample_rate, 0.50)
    elif committed_count < 4:
        effective_rate = max(sample_rate, 0.35)
    else:
        effective_rate = sample_rate
    generator = rng if rng is not None else random
    return generator.random() < effective_rate


def known_reference_digest(kernel: str, width: int, height: int, iterations: int) -> str | None:
    if width != height:
        return None
    if kernel == "mandelbrot.v1":
        return REFERENCES.get((width, iterations))
    if kernel == "monte-carlo.v1":
        return MONTE_CARLO_REFERENCES.get((width, iterations))
    return None


def classify_verification(
    *,
    digest: str | None,
    reference_digest: str | None,
    spot_checked_tiles: int,
    spot_check_failures: int,
    total_tiles: int,
) -> str:
    """Explicitly distinguish verification level; never call unverified structural data trusted."""
    if spot_check_failures > 0:
        return "verification_failed"
    if digest and reference_digest:
        return "reference_matched" if digest == reference_digest else "checksum_mismatch"
    if total_tiles > 0 and spot_checked_tiles >= total_tiles:
        return "fully_verified"
    if spot_checked_tiles > 0:
        return "spot_checked"
    return "structurally_valid_unverified"


def sha256_uint16(values) -> str:
    return hashlib.sha256(struct.pack(f"<{len(values)}H", *values)).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
