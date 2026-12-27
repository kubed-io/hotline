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
from kubed.hotline.hub.records import (
    InboxOwner,
    InboxRecords,
    inbox_index_key,
    inbox_record_key,
    live_key,
    names_key,
)
from kubed.hotline.main import create_app
from tests.conftest import AGENTS, BACKENDS, covering
from tests.fakes import docketed, seconds_left

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 26, 12, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 26, 12, 0, 30, tzinfo=UTC)  # NOW + 30 s


# Two subjects of ``docs`` from one client, and the server token's admin (STA-1).
DANA = "default/docs@aaaaaaaaaaaaaaaa.claude"
ERIN = "default/docs@bbbbbbbbbbbbbbbb.claude"
ADMIN = "default/docs@6a36bdbf412c0c4c.claude"
OIDC = {
    "issuer": "https://id.example.com",
    "audience": "hotline",
    "jwks_uri": "https://id.example.com/jwks",
}


@pytest.fixture
async def inboxes(app) -> Inboxes:
    return await app.resolve(Inboxes)


@pytest.fixture
async def inbox_records(app) -> InboxRecords:
    return await app.resolve(InboxRecords)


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


@pytest.mark.usefixtures("racy")
async def test_names_index_lists_each_inbox_of_a_name(
    inboxes: Inboxes, inbox_records: InboxRecords, store: Store
) -> None:
    await asyncio.gather(
        inbox_records.touch(T, DANA, owner=InboxOwner("dana", "d-1", "claude")),
        inbox_records.touch(T, ADMIN, owner=InboxOwner(None, "admin", "claude")),
        inbox_records.touch(
            T, "ops/docs@.claude", owner=InboxOwner(None, None, "claude")
        ),
    )
    assert sorted(await inboxes.named(T, "docs")) == [ADMIN, DANA]
    assert await inboxes.named(T, "ops/docs") == ["ops/docs@.claude"]
    stored = await store.get(inbox_record_key(T, DANA))
    assert (stored["user"], stored["sub"], stored["client"]) == (
        "dana",
        "d-1",
        "claude",
    )

    await store.delete(names_key(T, "default/docs"))  # it expired
    await inbox_records.refresh(T, DANA)
    assert await store.get(names_key(T, "docs")) == [DANA]

    # A touch that writes a new owner in joins again too.
    await store.delete(names_key(T, "default/docs"))
    await inbox_records.touch(T, DANA, owner=InboxOwner("dana-s", "d-1", "claude"))
    assert await store.get(names_key(T, "docs")) == [DANA]


async def test_names_index_drops_a_forgotten_inbox(
    inboxes: Inboxes, inbox_records: InboxRecords, store: Store
) -> None:
    await inbox_records.touch(T, DANA, owner=InboxOwner("dana", None, "claude"))
    await inbox_records.touch(T, ERIN, owner=InboxOwner("erin", None, "claude"))
    await store.delete(inbox_record_key(T, DANA))
    assert await inboxes.named(T, "docs") == [ERIN]
    assert await store.get(names_key(T, "default/docs")) == [ERIN]


async def test_full_is_given_while_one_inbox(
    inboxes: Inboxes, inbox_records: InboxRecords
) -> None:
    await inbox_records.touch(T, DANA, owner=InboxOwner("dana", "d-1", "claude"))
    assert await inboxes.full(T, [DANA]) == {DANA: "docs@dana.claude"}


async def test_shown_is_plain_while_one_inbox(
    inboxes: Inboxes, inbox_records: InboxRecords
) -> None:
    web = "web/docs@aaaaaaaaaaaaaaaa.claude"
    await inbox_records.touch(T, web, owner=InboxOwner("dana", None, "claude"))
    await inbox_records.touch(T, ERIN, owner=InboxOwner("erin", None, "claude"))
    assert await inboxes.shown(T, [web, ERIN, "default/a2a"]) == {
        web: "web/docs",
        ERIN: "docs",
        "default/a2a": "a2a",
    }


async def test_shown_is_full_once_two(
    inboxes: Inboxes, inbox_records: InboxRecords
) -> None:
    await inbox_records.touch(T, DANA, owner=InboxOwner("dana", "d-1", "claude"))
    await inbox_records.touch(T, ADMIN, owner=InboxOwner(None, "admin", "claude"))
    want = {DANA: "docs@dana.claude", ADMIN: "docs@claude"}
    assert await inboxes.shown(T, [DANA, ADMIN]) == want
    assert await inboxes.full(T, [DANA, ADMIN]) == want


async def test_shown_uses_the_sub_on_a_shared_user_part(
    inboxes: Inboxes, inbox_records: InboxRecords
) -> None:
    """Dana and Erin's user parts are both ``dana``; Erin's ``sub`` is a third
    subject's user part, so Erin and the third both show their subject parts: the
    address neither alone holds passes to nobody (MAIL-24)."""
    third = "default/docs@cccccccccccccccc.claude"
    await inbox_records.touch(T, DANA, owner=InboxOwner("dana", "d-1", "claude"))
    await inbox_records.touch(T, ERIN, owner=InboxOwner("dana", "dana-2", "claude"))
    await inbox_records.touch(T, third, owner=InboxOwner("dana-2", "d-3", "claude"))
    other = "default/docs@bbbbbbbbbbbbbbbb.codex"
    await inbox_records.touch(T, other, owner=InboxOwner("dana", "dana-2", "codex"))
    assert await inboxes.shown(T, [DANA, ERIN, third, other]) == {
        DANA: "docs@d-1.claude",
        ERIN: "docs@bbbbbbbbbbbbbbbb.claude",
        third: "docs@cccccccccccccccc.claude",
        other: "docs@dana.codex",
    }


async def test_shown_uses_the_subject_part_when_the_sub_has_no_letter_or_digit(
    engine: dict[str, Any],
) -> None:
    """Beside OIDC a user name with no letter or digit (``李``) shows its ``sub``,
    and one whose ``sub`` has none either (``—``) its subject part."""
    app = create_app({**engine, "oidc": OIDC, "backends": BACKENDS, "agents": AGENTS})
    inboxes, inbox_records = await app.resolve(Inboxes), await app.resolve(InboxRecords)
    await inbox_records.touch(T, DANA, owner=InboxOwner(None, None, "claude"))
    await inbox_records.touch(T, ERIN, owner=InboxOwner(None, "u-7", "claude"))
    await inbox_records.touch(T, ADMIN, owner=InboxOwner("admin", "admin", "claude"))
    assert await inboxes.shown(T, [DANA, ERIN, ADMIN]) == {
        DANA: "docs@aaaaaaaaaaaaaaaa.claude",
        ERIN: "docs@u-7.claude",
        ADMIN: "docs@admin.claude",
    }


async def test_shown_of_a_forgotten_identity(
    inboxes: Inboxes, inbox_records: InboxRecords
) -> None:
    assert await inboxes.shown(T, [ERIN]) == {ERIN: "docs"}
    await inbox_records.touch(T, DANA, owner=InboxOwner("dana", None, "claude"))
    assert await inboxes.shown(T, [ERIN]) == {ERIN: "docs@claude"}
    assert await inboxes.full(T, [ERIN]) == {ERIN: "docs@claude"}


async def test_shown_is_plain_again_after_the_second_is_forgotten(
    inboxes: Inboxes, inbox_records: InboxRecords, store: Store
) -> None:
    await inbox_records.touch(T, DANA, owner=InboxOwner("dana", None, "claude"))
    await inbox_records.touch(T, ERIN, owner=InboxOwner("erin", None, "claude"))
    assert await inboxes.shown(T, [DANA]) == {DANA: "docs@dana.claude"}
    await store.delete(inbox_record_key(T, ERIN))
    assert await inboxes.shown(T, [DANA]) == {DANA: "docs"}


async def test_a_bare_record_gets_its_owner_back(
    inboxes: Inboxes, inbox_records: InboxRecords, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mail that lands in a forgotten inbox makes it without its owner's parts; the
    owner's next touch writes them in, and later mail keeps them."""
    monkeypatch.setattr(inboxes_module, "TOUCH_EVERY", 0)
    await inboxes.landed(T, DANA)
    assert await inboxes.full(T, [DANA]) == {DANA: "docs@claude"}
    await inbox_records.touch(T, DANA, owner=InboxOwner("dana", "d-1", "claude"))
    await inboxes.landed(T, DANA)
    assert await inboxes.full(T, [DANA]) == {DANA: "docs@dana.claude"}
    await inbox_records.refresh(T, DANA, owner=InboxOwner("dana-s", "d-1", "claude"))
    assert await inboxes.full(T, [DANA]) == {DANA: "docs@dana-s.claude"}


async def test_a_bare_record_beside_oidc_shows_its_client_alone(
    engine: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """MAIL-24: a record mail made without its owner has no known owner, so beside
    OIDC it shows ``<name>@<client>``, never its subject part: that is for a
    collision."""
    app = create_app({**engine, "oidc": OIDC, "backends": BACKENDS, "agents": AGENTS})
    inboxes, inbox_records = await app.resolve(Inboxes), await app.resolve(InboxRecords)
    monkeypatch.setattr(inboxes_module, "TOUCH_EVERY", 0)
    await inboxes.landed(T, DANA)
    await inbox_records.touch(T, ERIN, owner=InboxOwner("erin", "e-1", "claude"))
    assert await inboxes.shown(T, [DANA, ERIN]) == {
        DANA: "docs@claude",
        ERIN: "docs@erin.claude",
    }
    # Two such records would share ``docs@claude``: a full address never names two
    # inboxes, so each falls to its subject part.
    await inbox_records.refresh(T, ADMIN)
    assert await inboxes.shown(T, [DANA, ADMIN]) == {
        DANA: "docs@aaaaaaaaaaaaaaaa.claude",
        ADMIN: "docs@6a36bdbf412c0c4c.claude",
    }
