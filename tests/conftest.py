"""Shared fixtures: a server built from a config given in code."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Callable
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from kubed.mcp.store import Store

from kubed.hotline.hub import Hub, MemberRecords, TaskRecords
from kubed.hotline.main import create_app
from tests.fakes import FakeDocket, Scripted
from tests.served import fast_polls  # noqa: F401 - a fixture every module takes by name

BACKENDS: list[dict[str, Any]] = [
    {
        "name": "main",
        "kind": "openai_responses",
        "url": "http://agents.example.com/{name}/responses",
    }
]
AGENTS: list[dict[str, Any]] = [
    {"name": "assistant", "description": "A general assistant.", "backend": "main"},
    {
        "name": "reviewer",
        "description": "Reviews pull requests.",
        "backend": "main",
        "enabled": False,
    },
]


@pytest.fixture
def mcp():
    return create_app({"backends": BACKENDS, "agents": AGENTS})


@pytest.fixture
async def http(mcp) -> AsyncIterator[httpx2.AsyncClient]:
    transport = httpx2.ASGITransport(app=mcp.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


REDIS_HOST = os.environ.get("HOTLINE_TEST_REDIS_HOST")
ENGINES = [
    "memory",
    pytest.param(
        "redis",
        marks=pytest.mark.skipif(
            not REDIS_HOST, reason="HOTLINE_TEST_REDIS_HOST is not set"
        ),
    ),
]


@pytest.fixture(params=ENGINES)
def engine(request) -> dict[str, Any]:
    """The config fragment that picks a store engine, under a prefix of its own.
    Neither engine needs the server's lifespan: both connect on first use."""
    fragment: dict[str, Any] = {
        "store": {"engine": request.param, "prefix": f"hotline-test-{uuid4().hex}"}
    }
    if request.param == "redis":
        port = int(os.environ.get("HOTLINE_TEST_REDIS_PORT") or 6379)
        fragment["redis"] = {"host": REDIS_HOST, "port": port}
    return fragment


@pytest.fixture
def state(engine) -> Callable[..., Any]:
    def build(members: dict[str, Any] | None = None, **hub: Any):
        return create_app(
            {
                **engine,
                "hub": hub,
                "members": members or {},
                "backends": BACKENDS,
                "agents": AGENTS,
            }
        )

    return build


@pytest.fixture
def app(state):
    return state()


@pytest.fixture
async def records(app) -> TaskRecords:
    return await app.resolve(TaskRecords)


@pytest.fixture
async def members(app) -> MemberRecords:
    """The member records of ``app``, on the same store as ``store`` and ``racy``."""
    return await app.resolve(MemberRecords)


@pytest.fixture
async def store(app) -> Store:
    """The store of the same app as ``records``."""
    return await app.resolve(Store)


class _Yielding:
    """A store connection that lets other tasks run before every round trip. The
    memory engine never yields, so without this a ``gather`` runs one task at a time
    and no compare-and-set ever loses."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._conn, name)
        if not callable(attr):
            return attr

        async def call(*args: Any, **kwargs: Any) -> Any:
            await asyncio.sleep(0)
            return await attr(*args, **kwargs)

        return call


@pytest.fixture
def racy(store: Store, monkeypatch: pytest.MonkeyPatch) -> Store:
    """``store`` with every round trip yielding to the event loop, so racing writers
    interleave on the memory engine as they do on Redis."""
    real = store._conn

    async def conn() -> _Yielding:
        return _Yielding(await real())

    monkeypatch.setattr(store, "_conn", conn)
    return store


@pytest.fixture
def asked(store: Store, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """Every call on ``store``'s reads and writes, as ``(method, key)``, in order:
    a test that the store is never asked expects it empty. Each call goes on to
    the real method."""
    calls: list[tuple[str, Any]] = []
    for name in ("get", "get_many", "put", "update", "delete", "touch"):
        real = getattr(store, name)

        async def spy(key: Any, *args: Any, _name: str = name, _real=real, **kw: Any):
            if _name == "get_many":
                key = list(key)
            calls.append((_name, key))
            return await _real(key, *args, **kw)

        monkeypatch.setattr(store, name, spy)
    return calls


# Task and context ids a store key can't hold: kubed-mcp refuses a key that is empty
# or holds whitespace or a control character. ``""`` makes ``task:``, a key it takes.
UNKEYABLE = ["", " ", "a b", "x\x07"]


@pytest.fixture
def scripted() -> Scripted:
    """The backend every configured agent reaches through ``hub``. A test sets its
    ``results``, ``gate`` or ``raises``."""
    return Scripted([])


@pytest.fixture
def docket() -> FakeDocket:
    """The Docket ``hub``'s turns are queued on. It runs nothing unless given ``run``."""
    return FakeDocket()


@pytest.fixture
async def hub(app, scripted: Scripted, docket: FakeDocket) -> Hub:
    """The app's ``Hub``, with ``scripted`` for the backend and ``docket`` for Docket."""
    from kubed.mcp.tasks import Docket

    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app.override(OpenAIResponsesBackend, scripted)
    app.override(Docket, docket)
    return await app.resolve(Hub)
