"""An ASGI transport that hands over each body chunk as the app sends it.

``httpx2.ASGITransport`` buffers the whole body until the app returns, so no SSE
event would reach the adapter before the stream's end. Test only.
"""

from __future__ import annotations

from typing import Any

import anyio
import httpx2


def asgi_scope(request: httpx2.Request) -> dict[str, Any]:
    """The ``http`` scope of ``request``, as ``httpx2.ASGITransport`` builds it."""
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": request.method,
        "headers": [(k.lower(), v) for k, v in request.headers.raw],
        "scheme": request.url.scheme,
        "path": request.url.path,
        "raw_path": request.url.raw_path.split(b"?")[0],
        "query_string": request.url.query,
        "server": (request.url.host, request.url.port),
        "client": ("127.0.0.1", 123),
        "root_path": "",
    }


class StreamingASGITransport(httpx2.AsyncBaseTransport):
    """Enter and leave it in the test's own task: ``async with client_for(...)``
    inside the test, never in a fixture."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __aenter__(self) -> StreamingASGITransport:
        self._group = anyio.create_task_group()
        await self._group.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> bool | None:
        self._group.cancel_scope.cancel()
        return await self._group.__aexit__(*exc)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        body = await request.aread()
        chunks_in, chunks_out = anyio.create_memory_object_stream[bytes](16)
        head: dict[str, Any] = {}
        started, scope = anyio.Event(), anyio.CancelScope()
        delivered = False

        async def receive() -> dict[str, Any]:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            await anyio.sleep_forever()
            raise AssertionError("unreachable")

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                head.update(message)
                started.set()
            elif message["type"] == "http.response.body":
                await chunks_in.send(message.get("body", b""))
                if not message.get("more_body"):
                    chunks_in.close()

        async def run() -> None:
            with scope:
                try:
                    await self.app(asgi_scope(request), receive, send)
                finally:
                    chunks_in.close()
                    started.set()

        self._group.start_soon(run)
        await started.wait()

        class Body(httpx2.AsyncByteStream):
            async def __aiter__(self):
                async for chunk in chunks_out:
                    yield chunk

            async def aclose(self) -> None:
                scope.cancel()
                chunks_out.close()

        return httpx2.Response(
            head.get("status", 500), headers=head.get("headers", []), stream=Body()
        )
