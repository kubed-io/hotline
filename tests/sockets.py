"""A WebSocket client of an ASGI app, in the test's own loop (MCP-43's tests).

``socket(asgi, path)`` sends ``websocket.connect`` and runs the app's call in a task;
the client reads what the app sends. Nothing is served and nothing is added: the
messages are ASGI's own. Leaving the block sends ``websocket.disconnect``, unless
``disconnect`` already did or the app's call has returned, and fails the test when
the call doesn't return within ``ENDS``: a handler that runs on after its client is
gone.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest

from tests.served import ENDS


class Socket:
    """The client's end: what the app sent, read in order."""

    def __init__(self) -> None:
        self.to_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.from_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.gone = False

    async def _next(self, timeout: float) -> dict[str, Any]:
        async with asyncio.timeout(timeout):
            return await self.from_app.get()

    async def accepted(self, timeout: float = ENDS) -> None:
        message = await self._next(timeout)
        assert message["type"] == "websocket.accept", message

    async def text(self, timeout: float = ENDS) -> str:
        message = await self._next(timeout)
        assert message["type"] == "websocket.send", message
        return message["text"]

    async def closed(self, timeout: float = ENDS) -> tuple[int, str]:
        message = await self._next(timeout)
        assert message["type"] == "websocket.close", message
        return message.get("code", 1000), message.get("reason") or ""

    async def silent(self, seconds: float) -> None:
        """Fails on anything the app sends within ``seconds``."""
        await asyncio.sleep(seconds)
        assert self.from_app.empty(), self.from_app.get_nowait()

    async def disconnect(self, code: int = 1000) -> None:
        """The client leaves with ``code``, as uvicorn tells the app at a stop
        (``1012``)."""
        self.gone = True
        await self.to_app.put({"type": "websocket.disconnect", "code": code})


@asynccontextmanager
async def socket(
    asgi: Any, path: str, headers: dict[str, str] | None = None
) -> AsyncIterator[Socket]:
    """A WebSocket to ``asgi`` at ``path``, for the block."""
    ws = Socket()
    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "scheme": "ws",
        "server": ("test", 80),
        "client": ("127.0.0.1", 50000),
        "root_path": "",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [
            (b"host", b"test"),
            *((k.lower().encode(), v.encode()) for k, v in (headers or {}).items()),
        ],
        "subprotocols": [],
    }
    await ws.to_app.put({"type": "websocket.connect"})
    call = asyncio.create_task(asgi(scope, ws.to_app.get, ws.from_app.put))
    try:
        yield ws
    finally:
        if not ws.gone and not call.done():
            await ws.to_app.put({"type": "websocket.disconnect", "code": 1000})
        done, _ = await asyncio.wait({call}, timeout=ENDS)
        if not done:
            call.cancel()
            pytest.fail("the socket's handler ran on after its client left")
        call.result()
