"""Production entry point for one relay behind an HTTPS reverse proxy."""
import os
import re

import uvicorn

from benchmarks.remote import bridge_url


def validate_settings():
    origin = os.environ.get("SWARM_RELAY_ORIGIN", "")
    key = os.environ.get("SWARM_RELAY_KEY", "")
    if not re.fullmatch(r"https://[a-z0-9.-]+(?::[1-9][0-9]{0,4})?", origin):
        raise ValueError("SWARM_RELAY_ORIGIN must be a lowercase HTTPS origin without a path")
    bridge_url(origin)
    if not re.fullmatch(r"[a-f0-9]{64}", key):
        raise ValueError("SWARM_RELAY_KEY must contain 64 lowercase hexadecimal characters")


def server_config():
    try:
        validate_settings()
    except ValueError as error:
        raise SystemExit(str(error)) from None
    host = os.environ.get("SWARM_RELAY_HOST", "0.0.0.0")
    return uvicorn.Config("benchmarks.relay:app", host=host, port=8090, workers=1,
                proxy_headers=False, access_log=False, ws="websockets-sansio",
                ws_max_size=1048576, ws_per_message_deflate=False,
                limit_concurrency=128, timeout_graceful_shutdown=8)


if __name__ == "__main__":
    uvicorn.Server(server_config()).run()
