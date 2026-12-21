"""Production coordinator ASGI entry point delegating to modular coordinator components."""

from benchmarks.lan_probe import app

__all__ = ["app"]
