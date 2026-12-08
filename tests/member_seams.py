"""Seams shared by the ``hotline member`` tests: an event loop on a thread, a
synchronous client's way into an ASGI app or a served one, and the store seam's
services as the CLI's own thread sees them."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2

from kubed.hotline.domain import DEFAULT_TENANT
from kubed.hotline.hub import Hub, Mail, Members
from kubed.hotline.member_cli import run
from tests.served import ENDS, Served

__all__ = ["ENDS", "Bridge", "Loop", "OnLoop", "Setup", "SyncASGI"]


class Loop:
    """One event loop on a thread of its own. The memory store is one per event loop,
    so every call a test makes, through HTTP or the store seam, runs on this one."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._thread.start()

    def call(self, coro: Coroutine[Any, Any, Any]) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(ENDS)

    def close(self) -> None:
        async def cancel() -> None:
            others = asyncio.all_tasks() - {asyncio.current_task()}
            for task in others:
                task.cancel()
            await asyncio.gather(*others, return_exceptions=True)

        self.call(cancel())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(ENDS)
        self.loop.close()


class SyncASGI(httpx2.BaseTransport):
    """A synchronous client's way into an ASGI app, on ``loop``."""

    def __init__(self, app: Any, loop: Loop) -> None:
        self._transport = httpx2.ASGITransport(app=app)
        self._loop = loop

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        body = request.read()

        async def call() -> httpx2.Response:
            sent = httpx2.Request(
                request.method, request.url, headers=request.headers, content=body
            )
            got = await self._transport.handle_async_request(sent)
            return httpx2.Response(
                got.status_code, headers=got.headers, content=await got.aread()
            )

        return self._loop.call(call())


class OnLoop:
    """A hub service as the CLI's own thread sees it: each call hops to ``loop`` (a
    ``Loop`` or a bare event loop)."""

    def __init__(self, service: Any, loop: Loop | asyncio.AbstractEventLoop) -> None:
        self._service = service
        self._loop = loop.loop if isinstance(loop, Loop) else loop

    def __getattr__(self, name: str) -> Callable[..., Any]:
        method = getattr(self._service, name)

        async def call(*args: Any, **kwargs: Any) -> Any:
            return await asyncio.wrap_future(
                asyncio.run_coroutine_threadsafe(method(*args, **kwargs), self._loop)
            )  # bounded by the caller's own run

        return call


@dataclass
class Setup:
    app: Any
    mode: str
    loop: Loop

    def __post_init__(self) -> None:
        self.asgi = self.app.server.http_app()

    def client(self, **kwargs: Any) -> httpx2.Client:
        return httpx2.Client(transport=SyncASGI(self.asgi, self.loop), **kwargs)

    def env(self, **extra: str) -> dict[str, str]:
        return ({"HOTLINE_URL": "http://test"} if self.mode == "http" else {}) | extra

    def cli(self, argv: list[str], env: dict[str, str], cwd: Path | None = None) -> int:
        if self.mode == "http":
            return run(argv, env, cwd, client_factory=lambda **kw: self.client(**kw))

        async def members() -> OnLoop:
            return OnLoop(await self.app.resolve(Members), self.loop)

        async def mail() -> OnLoop:
            return OnLoop(await self.app.resolve(Mail), self.loop)

        async def hub() -> OnLoop:
            return OnLoop(await self.app.resolve(Hub), self.loop)

        return run(argv, env, cwd, members_of=members, mail_of=mail, hub_of=hub)

    def record(self, namespace: str, name: str) -> Any:
        found = self.loop.call(self._find(namespace, name))
        return None if found is None else found.record

    async def _find(self, namespace: str, name: str) -> Any:
        members = await self.app.resolve(Members)
        return await members.find(DEFAULT_TENANT, namespace, name)

    def agent(self, name: str) -> dict[str, Any] | None:
        with self.client(base_url="http://test") as web:
            listed = web.get("/agents", params={"status": "all"}).json()["agents"]
        return next((a for a in listed if a["name"].endswith(name)), None)


class Bridge(httpx2.BaseTransport):
    """A synchronous client's way into the served app, from a thread: each request
    hops to ``loop`` and goes through ``served.http``."""

    def __init__(self, served: Served, loop: asyncio.AbstractEventLoop) -> None:
        self._served, self._loop = served, loop

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        content = request.read()

        async def call() -> httpx2.Response:
            got = await self._served.http.request(
                request.method,
                str(request.url),
                headers=request.headers,
                content=content,
            )
            return httpx2.Response(
                got.status_code, headers=got.headers, content=got.content
            )

        future = asyncio.run_coroutine_threadsafe(call(), self._loop)
        return future.result(ENDS)
