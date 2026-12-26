"""Inboxes: made by a touch, kept by a read, live for a while after one (MAIL-15,
MAIL-23, MAIL-30, STA-1)."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

import pytest
from kubed.mcp.store import Store

from kubed.hotline.domain import DEFAULT_TENANT as T
from kubed.hotline.hub import Inboxes
from kubed.hotline.hub import inboxes as inboxes_module
from kubed.hotline.hub import records as records_module
from kubed.hotline.hub.records import inbox_index_key, inbox_record_key, live_key
from kubed.hotline.main import create_app
from tests.conftest import AGENTS, BACKENDS, covering
from tests.fakes import docketed, seconds_left

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 26, 12, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 26, 12, 0, 30, tzinfo=UTC)  # NOW + 30 s


@pytest.fixture
async def inboxes(app) -> Inboxes:
    return await app.resolve(Inboxes)


def at(monkeypatch: pytest.MonkeyPatch, when: datetime) -> None:
    monkeypatch.setattr(records_module, "clock", lambda: when)


@pytest.mark.usefixtures("racy")
async def test_a_touch_makes_an_inbox_once(
    inboxes: Inboxes, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    await asyncio.gather(
        inboxes.touch(T, "default/docs"),
        inboxes.touch(T, "ops/builds"),
        inboxes.touch(T, "default/docs"),
        inboxes.touch(T, "ops/builds"),
    )
    assert await inboxes.exists(T, "default/docs") is True
    assert sorted(await inboxes.listing(T)) == ["default/docs", "ops/builds"]

    made = (await store.get(inbox_record_key(T, "default/docs")))["created_at"]
    monkeypatch.setattr(inboxes_module, "TOUCH_EVERY", 0)
    await inboxes.touch(T, "default/docs")
    after = (await store.get(inbox_record_key(T, "default/docs")))["created_at"]
    assert after == made


async def test_a_touch_writes_once_a_minute(
    inboxes: Inboxes, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    await inboxes.touch(T, "default/docs")
    await store.delete(inbox_record_key(T, "default/docs"))
    await inboxes.touch(T, "default/docs")
    assert await inboxes.exists(T, "default/docs") is False

    monkeypatch.setattr(inboxes_module, "TOUCH_EVERY", 0)
    await inboxes.touch(T, "default/docs")
    assert await inboxes.exists(T, "default/docs") is True


async def test_a_configured_name_has_no_inbox(engine: dict[str, Any]) -> None:
    worker = {"name": "wk", "description": "Only in work.", "backend": "main"}
    app = create_app(
        {
            **engine,
            "backends": BACKENDS,
            "agents": [*AGENTS, {**worker, "tenants": ["work"]}],
        }
    )
    inboxes = await app.resolve(Inboxes)
    await inboxes.touch(T, "default/wk")
    assert await inboxes.exists(T, "default/wk") is False
    assert await inboxes.listing(T) == []


async def test_a_forgotten_inbox_leaves_the_index(
    inboxes: Inboxes, store: Store
) -> None:
    await inboxes.touch(T, "default/docs")
    await inboxes.touch(T, "ops/builds")
    await store.delete(inbox_record_key(T, "default/docs"))
    assert await inboxes.listing(T) == ["ops/builds"]
    assert await store.get(inbox_index_key(T)) == ["ops/builds"]


async def test_a_kept_inbox_moves_to_the_front_of_the_index(
    inboxes: Inboxes, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    await inboxes.touch(T, "default/docs")
    await inboxes.touch(T, "ops/builds")
    await store.delete(inbox_index_key(T))  # it expired: no name was new for a week
    monkeypatch.setattr(inboxes_module, "TOUCH_EVERY", 0)
    await inboxes.landed(T, "default/docs")
    assert await inboxes.listing(T) == ["default/docs"]
    await inboxes.read(T, "ops/builds")
    await inboxes.landed(T, "default/docs")
    assert await inboxes.listing(T) == ["default/docs", "ops/builds"]


async def test_a_prune_keeps_an_inbox_made_again_meanwhile(
    inboxes: Inboxes, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    await inboxes.touch(T, "default/docs")
    await store.delete(inbox_record_key(T, "default/docs"))
    monkeypatch.setattr(inboxes_module, "TOUCH_EVERY", 0)
    real = store.get_many
    raced: list[bool] = []

    async def get_many(keys: Any) -> list[Any]:
        found = await real(keys)
        if not raced:  # listing has seen the record gone; a touch makes it again
            raced.append(True)
            await inboxes.touch(T, "default/docs")
        return found

    monkeypatch.setattr(store, "get_many", get_many)
    await inboxes.listing(T)
    assert await store.get(inbox_index_key(T)) == ["default/docs"]
    assert await inboxes.listing(T) == ["default/docs"]


async def test_a_read_is_live_for_90_seconds(
    app: Any, inboxes: Inboxes, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    at(monkeypatch, NOW)
    await inboxes.read(T, "default/docs")
    assert await inboxes.live(T, ["default/docs"]) == [True]
    expiry = datetime.fromisoformat(await store.get(live_key(T, "default/docs")))
    assert (expiry - NOW).total_seconds() == 90
    assert 0 < await seconds_left(app, live_key(T, "default/docs")) <= 90


async def test_liveness_only_extends(
    inboxes: Inboxes, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    at(monkeypatch, LATER)
    await inboxes.read(T, "default/docs")
    at(monkeypatch, NOW)  # a replica whose clock is behind
    await inboxes.read(T, "default/docs")
    expiry = datetime.fromisoformat(await store.get(live_key(T, "default/docs")))
    assert (expiry - NOW).total_seconds() == 120


async def test_a_failing_touch_never_raises(
    inboxes: Inboxes,
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Broken(Exception):
        pass

    async def update(*args: Any, **kwargs: Any) -> Any:
        raise Broken("redis.example.com:6379 refused default/docs")

    monkeypatch.setattr(store, "update", update)
    caplog.set_level(logging.WARNING)
    await inboxes.touch(T, "default/docs")
    [record] = [r for r in caplog.records if r.levelno >= logging.WARNING]
    text = record.getMessage()
    assert "Broken" in text
    assert "example.com" not in text
    assert "docs" not in text


async def test_a_read_that_isnt_made_live_arms_no_lapse(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``jobs/x`` is covered, so a read that is made live arms its ``lapse:``."""
    app = state(notifiers=covering("jobs"))
    docket = docketed(app)
    inboxes, store = await app.resolve(Inboxes), await app.resolve(Store)
    real = store.update

    async def update(key: str, *args: Any, **kwargs: Any) -> Any:
        if key == live_key(T, "jobs/x"):
            raise RuntimeError("redis.example.com")
        return await real(key, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(store, "update", update)
        await inboxes.read(T, "jobs/x")
    assert docket.replaced == []
    await inboxes.read(T, "jobs/x")
    assert docket.replaced == [("t:default:lapse:jobs/x", ("default", "jobs/x"))]
