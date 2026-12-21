"""Outbound coordinator connection. Only worker protocol frames cross the bridge."""
import asyncio
import hashlib
import json
import secrets
from urllib.parse import urlsplit

from starlette.websockets import WebSocketDisconnect, WebSocketState
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed


def bridge_url(origin):
    target = urlsplit(origin)
    if (not target.hostname or target.username is not None or target.path or
            target.query or target.fragment or target.port == 0):
        raise ValueError("Expected a bare origin")
    if target.scheme == "https":
        return "wss://" + target.netloc + "/bridge"
    if target.scheme == "http" and target.hostname in {"127.0.0.1", "localhost", "::1"}:
        return "ws://" + target.netloc + "/bridge"
    raise ValueError("Relay requires HTTPS")


class Bridge:
    def __init__(self, socket):
        self.socket = socket
        self.application_state = WebSocketState.CONNECTED

    async def receive_text(self):
        try:
            return await self.socket.recv()
        except ConnectionClosed as exc:
            raise WebSocketDisconnect() from exc

    async def receive(self):
        try:
            data = await self.socket.recv()
        except ConnectionClosed as exc:
            raise WebSocketDisconnect() from exc
        if isinstance(data, (bytes, bytearray)):
            return {"type": "websocket.receive", "bytes": bytes(data)}
        return {"type": "websocket.receive", "text": data}

    async def send_json(self, data):
        try:
            await self.socket.send(json.dumps(data))
        except ConnectionClosed as exc:
            raise WebSocketDisconnect() from exc

    async def close(self, code=1000, reason=""):
        self.application_state = WebSocketState.DISCONNECTED
        await self.socket.close(code, reason)


async def invite(origin, key, handler):
    token = secrets.token_hex(32)
    socket = await connect(bridge_url(origin), additional_headers={"Authorization": "Bearer " + key},
                           open_timeout=5, close_timeout=2, max_size=1048576, proxy=None)
    try:
        await socket.send(hashlib.sha256(token.encode()).hexdigest())
        if await asyncio.wait_for(socket.recv(), 5) != "ready":
            raise ValueError("Relay unavailable")
    except BaseException:
        await socket.close()
        raise

    async def run():
        bridge = Bridge(socket)
        try:
            await handler(bridge, token)
        finally:
            await bridge.close()

    return origin + "/#join=" + token, asyncio.create_task(run())
