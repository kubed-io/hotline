"""The end-to-end harness: Hotline's real composition served in process, its lifespan
and Docket worker running, and its backend reaching a mock: an ``OpenAIMock``,
an ``N8nMock`` with ``n8n_config``, or an ``A2AMock``.

The only override is the backend's HTTP client (``httpx2.AsyncClient``). Imported as
``tests.served`` by every end-to-end and replica test, with the read they share.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any, Protocol

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from kubed.mcp import QuickMCP

from kubed.hotline.domain import DEFAULT_TENANT, TaskRecord
from kubed.hotline.hub import Hub
from tests.fakes import CALLER_ID, naming
from tests.mock_backends import OpenAIMock, Seen, client_for
from tests.streaming_asgi import StreamingASGITransport

# Every bounded wait of an end-to-end test, and the hub's waits: none is an assertion
# on timing.
ENDS = 10.0
BASE = "http://test"

# The OpenAI MCP tool ``deployer`` carries; its call needs an approval.
TOOL = {
    "type": "mcp",
    "server_label": "ops",
    "server_url": "https://ops.example.com/mcp",
    "require_approval": "always",
}
_OPENAI: dict[str, Any] = {
    "kind": "openai_responses",
    "url": "http://openai.example.com/v1/responses",
    "auth": {"type": "bearer", "token": "sk-test"},
}
BACKENDS: list[dict[str, Any]] = [
    {"name": "openai", **_OPENAI},
    # ``stream`` is the backend entry's, never an agent's: a streaming agent needs a
    # backend of its own.
    {"name": "openai-stream", **_OPENAI, "stream": True},
]
AGENTS: list[dict[str, Any]] = [
    {
        "name": "assistant",
        "description": "A general assistant.",
        "backend": "openai",
        "model": "gpt-5",
    },
    {
        "name": "deployer",
        "description": "Deploys, once a deploy is approved.",
        "backend": "openai",
        "model": "gpt-5",
        "body": {"tools": [TOOL]},
    },
    {
        "name": "worker",
        "description": "Works in the background.",
        "backend": "openai",
        "model": "gpt-5",
        "body": {"background": True},
    },
    {
        "name": "streamer",
        "description": "Streams its answer.",
        "backend": "openai-stream",
        "model": "gpt-5",
    },
]


def config(store: dict[str, Any], **hub: Any) -> dict[str, Any]:
    """The config of an end-to-end app: ``store`` is the ``engine`` fixture's
    fragment, and ``hub`` adds to the hub section."""
    return {
        **store,
        "hub": {"default_wait": ENDS, "max_wait": ENDS, **hub},
        "backends": BACKENDS,
        "agents": AGENTS,
    }


# ``assistant`` as an n8n standalone Agent behind its webhook channel, as ``N8nMock``
# serves it: two approvals for "send an email" (BCK-7, BCK-11).
N8N_BACKENDS: list[dict[str, Any]] = [
    {
        "name": "n8n",
        "kind": "openai_responses",
        "url": "http://n8n.example.com/agent-webhook/assistant/responses",
        "continuity": "conversation",
        "approvals_url": "http://n8n.example.com/agent-webhook/assistant/approvals",
        "auth": {"type": "bearer", "token": "n8n-token"},
    }
]
N8N_AGENTS: list[dict[str, Any]] = [
    {
        "name": "assistant",
        "description": "An n8n agent that asks before it sends an email.",
        "backend": "n8n",
    }
]


def n8n_config(store: dict[str, Any], **hub: Any) -> dict[str, Any]:
    """``config``, with ``assistant`` on n8n (``N8nMock``) and no other agent."""
    return {
        **config(store, **hub),
        "backends": N8N_BACKENDS,
        "agents": N8N_AGENTS,
    }


class Mock(Protocol):
    """What ``serving`` needs of a mock backend: its ASGI app, and a way to let go
    of what it holds (``OpenAIMock``, ``N8nMock``, ``tests.mock_a2a.A2AMock``)."""

    app: Any

    def release(self) -> None: ...


@dataclass
class Served:
    """An app being served: its ASGI app, and a client of it at ``http://test``."""

    app: QuickMCP
    asgi: Any
    http: httpx2.AsyncClient

    def mcp(
        self, headers: dict[str, str | None] | None = None, **options: Any
    ) -> Client:
        """An MCP client at ``http://test/mcp``, sending ``headers``, named
        ``tester`` unless they say otherwise (``tests.fakes.naming``); ``options`` go
        to ``fastmcp.Client`` (``mode="legacy"`` for a client without tasks). Use it
        as ``async with``."""
        asgi = self.asgi

        def factory(**kwargs: Any) -> httpx2.AsyncClient:
            return httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=asgi), **kwargs
            )

        transport = StreamableHttpTransport(
            f"{BASE}/mcp", headers=naming(headers), httpx_client_factory=factory
        )
        return Client(transport, **options)


@asynccontextmanager
async def serving(
    app: QuickMCP,
    mock: Mock,
    *,
    streaming: bool = False,
    release: bool = True,
) -> AsyncIterator[Served]:
    """Serves ``app`` with its backend reaching ``mock``, streaming the mock's
    responses when ``streaming``.

    Use it with ``async with`` inside the test, never in a fixture:
    ``StreamingASGITransport`` opens its task group in the task that enters it. The
    backend's client is entered first, so it outlives the lifespan's worker; then the
    lifespan; then ``Served.http``.

    Leaving it releases whatever ``mock`` still holds (``OpenAIMock.release``; an
    ``N8nMock`` holds nothing), so a turn left running ends rather than keep Docket's
    worker waiting on it; the lifespan's exit is bounded by ``ENDS``, so a turn that
    still won't end fails the test with ``TimeoutError`` rather than hang it. Assert
    on what the mock saw inside the block: release lets a held request answer.

    With ``release=False`` leaving it releases nothing, and the caller releases
    ``mock`` itself: a replica stopped mid-test leaves what the backend holds held,
    as a rolling restart does.
    """
    asgi = app.server.http_app()
    async with client_for(mock.app, streaming) as backend:
        app.override(httpx2.AsyncClient, backend)
        async with _bounded_exit(asgi.router.lifespan_context(asgi)):
            try:
                transport = StreamingASGITransport(asgi)
                async with httpx2.AsyncClient(
                    transport=transport, base_url=BASE
                ) as http:
                    yield Served(app=app, asgi=asgi, http=http)
            finally:
                if release:
                    mock.release()


@asynccontextmanager
async def _bounded_exit(
    context: AbstractAsyncContextManager[Any],
) -> AsyncIterator[None]:
    """``context``, whose exit fails with ``TimeoutError`` after ``ENDS``.

    The lifespan may swallow the timeout's cancel and end quietly, its held turn
    cancelled with it, so the timeout is checked as well as raised."""
    await context.__aenter__()
    try:
        yield
    except BaseException as error:
        async with asyncio.timeout(ENDS) as bound:
            suppressed = await context.__aexit__(
                type(error), error, error.__traceback__
            )
        _check(bound)
        if not suppressed:
            raise
    else:
        async with asyncio.timeout(ENDS) as bound:
            await context.__aexit__(None, None, None)
        _check(bound)


def _check(bound: asyncio.Timeout) -> None:
    if bound.expired():
        raise TimeoutError(
            f"the server took over {ENDS}s to stop: a turn was still running"
        )


def posts(mock: OpenAIMock) -> list[Seen]:
    """The mock's ``POST /v1/responses`` requests: one per turn."""
    return [
        r for r in mock.requests if r.method == "POST" and r.path == "/v1/responses"
    ]


@pytest.fixture
def fast_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pending job is checked every 0.2 s, not after 2, 4, 8 … 60 s (BCK-33)."""
    from kubed.hotline.hub import jobs

    monkeypatch.setattr(jobs, "PAUSES", (0.2,))


@pytest.fixture
def slow_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pending job's first check comes a minute out, not 2 s (BCK-33): only an
    event can bring its result within a test."""
    from kubed.hotline.hub import jobs

    monkeypatch.setattr(jobs, "PAUSES", (60.0,))


async def stored(
    app: QuickMCP,
    task_id: str,
    caller: str = CALLER_ID,
    *,
    tenant: str = DEFAULT_TENANT,
) -> TaskRecord:
    """``caller``'s task in ``tenant`` as ``app``'s hub reads it from the store."""
    return await (await app.resolve(Hub)).get(tenant, caller, task_id)
