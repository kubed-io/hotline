"""Shared fixtures: a server built from a config given in code."""

from __future__ import annotations

import asyncio
import gc
import logging
import os
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from kubed.mcp.store import Store

from kubed.hotline.hub import Hub, TaskRecords
from kubed.hotline.main import create_app
from tests.fakes import FakeDocket, Scripted
from tests.served import fast_checks, slow_checks  # noqa: F401 - a fixture every module takes by name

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


@pytest.fixture(scope="module", autouse=True)
def _collected() -> Iterator[None]:
    """Collects garbage between modules, never inside a test: what 3,300 tests leave in
    one process makes a full collection take seconds late in a run, and a test that
    waits a short time fails when it lands there. Freezing takes what is left out of
    every later collection."""
    yield
    gc.collect()
    gc.freeze()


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


def sweep(prefix: str) -> int:
    """Unlinks the keys under ``prefix`` on the test Redis: a test's own prefix and
    nothing else, never a flush. Two SCANs: the store's ``<prefix>:*`` and Docket's,
    which kubed-mcp keeps under ``<prefix>-tasks:*``. How many went."""
    import redis

    port = int(os.environ.get("HOTLINE_TEST_REDIS_PORT") or 6379)
    client = redis.Redis(host=REDIS_HOST, port=port)
    try:
        gone = 0
        for match in (f"{prefix}:*", f"{prefix}-tasks:*"):
            for batch in _batches(client.scan_iter(match=match, count=500)):
                gone += client.unlink(*batch)
        return gone
    finally:
        client.close()


def _batches(keys: Any, size: int = 500) -> Iterator[list[Any]]:
    batch: list[Any] = []
    for key in keys:
        batch.append(key)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


@pytest.fixture
def own_prefix() -> Iterator[str]:
    """A store prefix of the test's own, for a test that builds its own Redis config.
    On the test Redis its keys are unlinked afterwards, as ``engine``'s are."""
    prefix = f"hotline-test-{uuid4().hex}"
    try:
        yield prefix
    finally:
        if REDIS_HOST:
            sweep(prefix)


@pytest.fixture(params=ENGINES)
def engine(request) -> Iterator[dict[str, Any]]:
    """The config fragment that picks a store engine, under a prefix of its own.
    Neither engine needs the server's lifespan: both connect on first use. On redis
    the test's own keys are unlinked afterwards: boxes and records never expire."""
    prefix = f"hotline-test-{uuid4().hex}"
    fragment: dict[str, Any] = {"store": {"engine": request.param, "prefix": prefix}}
    if request.param == "redis":
        port = int(os.environ.get("HOTLINE_TEST_REDIS_PORT") or 6379)
        fragment["redis"] = {"host": REDIS_HOST, "port": port}
    try:
        yield fragment
    finally:
        if request.param == "redis":
            sweep(prefix)


def covering(*namespaces: str) -> list[dict[str, Any]]:
    """A ``notifiers`` config whose one webhook covers every name of ``namespaces``
    (MAIL-41): such a name takes mail before anyone uses it."""
    return [
        {
            "kind": "webhook",
            "addresses": ",".join(f"{ns}/*" for ns in namespaces),
            "url": "https://hooks.example.com/x",
        }
    ]


@pytest.fixture
def state(engine) -> Callable[..., Any]:
    def build(
        notifiers: list[dict[str, Any]] | None = None,
        mail: dict[str, Any] | None = None,
        backends: list[dict[str, Any]] | None = None,
        **hub: Any,
    ):
        return create_app(
            {
                **engine,
                "hub": hub,
                "mail": mail or {},
                "backends": BACKENDS if backends is None else backends,
                "agents": AGENTS,
                "notifiers": notifiers or [],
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
def sourced(app) -> None:
    """A live source `cat` claims the namespace `cat`; before ``hub`` resolves."""
    from kubed.hotline.backends.live import LiveSource, LiveSources

    app.override(LiveSources, LiveSources((LiveSource("cat", "cat", None, ()),)))


@pytest.fixture(params=["cat/x", "assistant"])
async def leaving(request, sourced, hub, monkeypatch):
    """`(agent, leave, text)`: a live `cat/x`, then the configured `assistant`; `leave()`
    takes it away, and `text` is what a task of it is failed with."""
    from kubed.hotline.backends import BackendRegistry
    from kubed.hotline.backends.live import LiveAgent

    registry = hub._backends
    assert isinstance(registry, BackendRegistry)
    registry.replace_live("cat", [LiveAgent(name="x", backend="main")])
    if request.param == "cat/x":
        return (
            "cat/x",
            lambda: registry.replace_live("cat", []),
            "the agent is no longer listed",
        )
    return (
        "assistant",
        lambda: monkeypatch.delitem(registry._agents, ("default", "assistant")),
        "the agent's backend failed (KeyError)",
    )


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


@pytest.fixture
def debug_logging() -> Iterator[Callable[..., None]]:
    """Sets the process's logging up at DEBUG, as ``hotline --log-level debug`` does,
    and puts it back after. kubed-mcp applies a component's holds only at this setup,
    which a test that never serves doesn't reach otherwise."""
    from kubed.mcp.logs import LOGS, LoggingSettings

    saved = {
        key: value.copy() if isinstance(value, (dict, list, set)) else value
        for key, value in vars(LOGS).items()
    }
    root = logging.getLogger()
    level, handlers = root.level, list(root.handlers)

    def setup(**levels: str) -> None:
        settings = LoggingSettings(level="DEBUG", levels=levels)
        LOGS._setup(settings, replace_root=False)

    yield setup
    for name in LOGS._touched:
        logging.getLogger(name).setLevel(logging.NOTSET)
    vars(LOGS).clear()
    vars(LOGS).update(saved)
    LOGS._apply()
    root.setLevel(level)
    for handler in set(root.handlers) - set(handlers):
        root.removeHandler(handler)
