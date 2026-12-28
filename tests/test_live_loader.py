"""The loader of live sets (STA-20) on the served app: the real composition, its
lifespan and bus, with the ``cat`` source declared. Each test takes ``engine``, so it
runs on the memory engine and, with a Redis at hand, on Redis too."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from kubed.mcp import QuickMCP
from kubed.mcp.store import Store

from kubed.hotline.backends import BackendRegistry
from kubed.hotline.backends.live import LiveAgent, LiveSource, LiveSources
from kubed.hotline.hub import LiveRecords, live
from kubed.hotline.hub.records import live_agents_key
from kubed.hotline.main import create_app
from tests.fakes import until
from tests.mock_backends import OpenAIMock
from tests.served import config, serving

pytestmark = pytest.mark.unit


def app_of(engine: dict[str, Any]) -> QuickMCP:
    app = create_app(config(engine))
    app.override(LiveSources, LiveSources((LiveSource("cat", "cat", None, ()),)))
    return app


def agents(*names: str) -> list[LiveAgent]:
    return [LiveAgent(name=name, backend="openai") for name in names]


async def held(app: QuickMCP) -> list[str]:
    """The names the app's registry holds in ``cat``."""
    registry = await app.resolve(BackendRegistry)
    return [e.name for e in registry.agents_in("default") if e.namespace == "cat"]


@asynccontextmanager
async def settled(app: QuickMCP) -> AsyncIterator[None]:
    """Serves ``app`` once its loader's first round has loaded, so what the test
    writes next is found by a message or a later round."""
    async with serving(app, OpenAIMock()):
        await asyncio.sleep(0.1)
        yield


@pytest.fixture
def reload(monkeypatch: pytest.MonkeyPatch):
    return lambda seconds: monkeypatch.setattr(live, "LIVE_RELOAD", seconds)


async def test_a_stored_set_is_served_before_any_write(engine, reload) -> None:
    reload(3600)
    await (await app_of(engine).resolve(LiveRecords)).replace("cat", agents("x"))
    app = app_of(engine)
    async with serving(app, OpenAIMock()):
        assert await held(app) == ["x"]


async def test_a_replace_is_heard(engine, reload) -> None:
    reload(3600)
    app = app_of(engine)
    async with settled(app):
        await (await app.resolve(LiveRecords)).replace("cat", agents("y"))
        await until(lambda: held(app), timeout=2)
        assert await held(app) == ["y"]


async def test_a_lost_message_is_made_good(engine, reload) -> None:
    reload(0.2)
    app = app_of(engine)
    entries = [a.model_dump(mode="json") for a in agents("z")]
    async with settled(app):
        await (await app.resolve(Store)).update(
            live_agents_key("cat"),
            lambda _: {"entries": entries},
            create=True,
            notify=False,
        )
        await until(lambda: held(app), timeout=2)
        assert await held(app) == ["z"]


async def test_a_failed_load_keeps_the_set(engine, reload, monkeypatch, caplog):
    async def failing(self: LiveRecords, source: str) -> Any:
        raise RuntimeError("secret-host")

    reload(0.2)
    app = app_of(engine)
    async with settled(app):
        await (await app.resolve(LiveRecords)).replace("cat", agents("x"))
        await until(lambda: held(app), timeout=2)
        monkeypatch.setattr(LiveRecords, "read", failing)
        with caplog.at_level(logging.WARNING):
            await until(lambda: "RuntimeError" in caplog.text, timeout=2)
        assert await held(app) == ["x"]
    assert "secret-host" not in caplog.text


async def test_a_failed_first_load_still_serves(engine, reload, monkeypatch) -> None:
    read, failing = LiveRecords.read, [True]

    async def flaky(self: LiveRecords, source: str) -> Any:
        if failing[0]:
            raise RuntimeError("down")
        return await read(self, source)

    reload(0.2)
    await (await app_of(engine).resolve(LiveRecords)).replace("cat", agents("x"))
    monkeypatch.setattr(LiveRecords, "read", flaky)
    app = app_of(engine)
    async with settled(app):
        assert await held(app) == []
        failing[0] = False
        await until(lambda: held(app), timeout=2)
        assert await held(app) == ["x"]


async def test_the_loader_stops_with_the_server(engine) -> None:
    def named() -> list[asyncio.Task[Any]]:
        return [t for t in asyncio.all_tasks() if t.get_name() == live.TASK_NAME]

    async with serving(app_of(engine), OpenAIMock()):
        assert len(named()) == 1
    assert named() == []
