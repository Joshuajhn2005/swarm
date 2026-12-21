"""File adapter for SWARM's distributed convolution kernel."""

import hashlib
import os
from pathlib import Path
import re

from packages.swarm_client import SwarmClient


MAX_SIDE = 2048
MAX_HEADER = 8192
WHITESPACE = b" \t\n\r\v\f"
HEADER_TOKEN = re.compile(rb"[^ \t\n\r\v\f#]+")
COMMENT = re.compile(rb"#[^\r\n]*")


def _read_frame(path: Path) -> tuple[bytes, int, int, bytes]:
    with path.open("rb") as source:
        header = source.read(MAX_HEADER)
        fields = []
        offset = 0
        for _ in range(4):
            while offset < len(header):
                if header[offset] in WHITESPACE:
                    offset += 1
                elif header[offset] == ord("#"):
                    offset = COMMENT.match(header, offset).end()
                else:
                    break
            token = HEADER_TOKEN.match(header, offset)
            if token is None:
                raise ValueError("Invalid PGM or PPM header")
            fields.append(token[0])
            offset = token.end()
        magic, width, height, max_value = fields
        if magic not in (b"P5", b"P6") or max_value != b"255":
            raise ValueError("Expected a binary 8-bit PGM (P5) or PPM (P6) with max value 255")
        if not all(len(value) <= 4 and value.isdigit() for value in (width, height)):
            raise ValueError("Invalid frame dimensions")
        w, h = int(width), int(height)
        if not (1 <= w <= MAX_SIDE and 1 <= h <= MAX_SIDE):
            raise ValueError(f"Frame dimensions must be 1–{MAX_SIDE}")
        if offset == len(header) or header[offset] not in WHITESPACE:
            raise ValueError("Frame header is missing the raster separator")
        # Consume one separator only: the first pixel may itself be whitespace.
        expected = w * h * (1 if magic == b"P5" else 3)
        file_size = source.seek(0, os.SEEK_END)
        separator = 2 if header[offset:offset + 2] == b"\r\n" and file_size == offset + 2 + expected else 1
        source.seek(offset + separator)
        pixels = source.read(expected + 1)
        if len(pixels) != expected:
            raise ValueError("Frame byte count does not match its dimensions")
    return magic, w, h, pixels


def filter_frame(
    client: SwarmClient, source: Path, output: Path, *, preset: str,
    backend: str, timeout: float, idempotency_key: str | None,
) -> dict:
    if source.resolve() == output.resolve():
        raise ValueError("Choose an output different from the source frame")
    if output.exists() and idempotency_key is None:
        raise FileExistsError(f"Output already exists: {output}")
    magic, width, height, pixels = _read_frame(source)
    channels = 1
    if magic == b"P6":
        rgba = bytearray(b"\xff") * (width * height * 4)
        for channel in range(3):
            rgba[channel::4] = pixels[channel::3]
        pixels = bytes(rgba)
        channels = 4

    job = client.submit_convolution(
        width, height, pixels, channels=channels, preset=preset, backend=backend,
        verify="spot_check", idempotency_key=idempotency_key,
    )
    snapshot = job.wait(timeout=timeout)
    status = snapshot["job"]["status"]
    if status != "completed":
        raise RuntimeError(f"Job {job.job_id} ended as {status}")
    result = job.result()
    digest = hashlib.sha256(result).hexdigest()
    report = snapshot.get("report") or {}
    if len(result) != width * height * channels or (report.get("sha256") and report["sha256"] != digest):
        raise ValueError(f"Job {job.job_id} returned an invalid frame")

    if channels == 4:
        rgb = bytearray(width * height * 3)
        for channel in range(3):
            rgb[channel::3] = result[channel::4]
        result = rgb
    file_bytes = magic + f"\n{width} {height}\n255\n".encode("ascii") + result
    try:
        destination = output.open("xb")
    except FileExistsError:
        with output.open("rb") as existing:
            if existing.read(len(file_bytes) + 1) != file_bytes:
                raise FileExistsError(f"Output already exists with different contents: {output}") from None
    else:
        try:
            with destination:
                destination.write(file_bytes)
        except OSError:
            output.unlink(missing_ok=True)
            raise
    return {"job_id": job.job_id, "output": str(output), "verification_status": snapshot["job"]["verification_status"]}
