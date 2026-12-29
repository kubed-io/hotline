"""Listening on request (MCP-43): ``a2a://inbox/_listen`` answers a one-use WebSocket
address for the caller's inbox, and the grant in it is taken once. Read over
in-process HTTP (``tests/served.py``); off HTTP (stdio) there is no address. The
socket (HTTP-8) is opened by ``tests/sockets.py`` at the address's path, and mail is
sent over MCP."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastmcp import Client
from kubed.mcp.bus import Bus
from kubed.mcp.store import Store, StoreUnavailable

from kubed.hotline.domain import DEFAULT_TENANT
from kubed.hotline.hub import Listening
from kubed.hotline.hub import mail as mail_module
from kubed.hotline.hub import records as records_module
from kubed.hotline.hub.listening import open_frame
from kubed.hotline.hub.records import landed_topic
from kubed.hotline.main import create_app
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, config, serving
from tests.signin import Issuer, issuer_fixture  # noqa: F401
from tests.sockets import socket
from tests.test_callers_e2e import jwt
from tests.test_inbox import DOCS, DOCS_ID, plain
from tests.test_library import miss, read_text
from tests.test_listener_e2e import app_of, under
from tests.test_prefix import PREFIX, P

pytestmark = pytest.mark.unit

LISTEN = "a2a://inbox/_listen"
ACME = {"Hotline-Tenant": "acme"}
URL = re.compile(r"ws://test/inbox/listen/(?P<tenant>[a-z0-9-]+)/(?P<grant>lsn_.+)")


async def listen(client: Client, uri: str = LISTEN) -> dict[str, Any]:
    return json.loads(await read_text(client, uri))


def grant_in(url: str) -> tuple[str, str]:
    """The tenant and the grant a listen ``url`` names."""
    found = URL.fullmatch(url)
    assert found is not None, url
    return found["tenant"], found["grant"]


async def test_listen_answers_a_one_use_address(engine, monkeypatch) -> None:
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(records_module, "clock", lambda: now)
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS) as docs,
    ):
        got = await listen(docs)
        listening = await app.resolve(Listening)
        tenant, grant = grant_in(got["url"])
        first = await listening.take(tenant, grant)
        second = await listening.take(tenant, grant)
    assert set(got) == {"url", "expires_at"}
    assert re.fullmatch(r"ws://test/inbox/listen/default/lsn_[0-9a-f]{64}", got["url"])
    assert datetime.fromisoformat(got["expires_at"]) == now + timedelta(seconds=60)
    assert first is not None and first.identity == DOCS_ID
    assert second is None


async def test_listen_uses_the_public_url(engine) -> None:
    app = create_app(
        {**config(engine), "a2a": {"public_url": "https://hotline.example.com/x/"}}
    )
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS) as docs,
    ):
        got = await listen(docs)
    assert got["url"].startswith("wss://hotline.example.com/x/inbox/listen/default/")


async def test_listen_keeps_the_prefix(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp({**DOCS, **P}) as docs,
    ):
        got = await listen(docs, f"{PREFIX}{LISTEN}")
        taken = await (await app.resolve(Listening)).take(*grant_in(got["url"]))
    assert taken is not None and taken.prefix == PREFIX
    assert PREFIX not in got["url"]


async def test_each_read_is_a_new_grant(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS) as docs,
    ):
        urls = {(await listen(docs))["url"] for _ in range(2)}
    assert len(urls) == 2


async def test_listen_is_an_inbox_read(engine) -> None:
    """MAIL-30: the read keeps the name live, as any inbox read does."""
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS) as docs,
    ):
        await listen(docs)
        rows = json.loads(await read_text(docs, "a2a://agents/_index.json"))
    [row] = [r for r in rows if r["uri"] == "a2a://agents/default/docs"]
    assert row["_meta"]["io.kubed.hotline/status"] == "online"


async def test_listen_is_never_listed(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS) as docs,
    ):
        rows = json.loads(await read_text(docs, "a2a://inbox/_index.json"))
    assert not [r for r in rows if r["uri"].endswith("_listen")]


async def test_listen_with_no_name_misses(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp({"Hotline-Agent": None}) as nobody,
    ):
        error = await miss(nobody, LISTEN)
    assert error.message == plain(LISTEN)


async def test_listen_by_a_covered_names_stranger_misses(
    engine, issuer: Issuer
) -> None:
    """MAIL-26: erin isn't the listener of ``jobs/x``, so it has no inbox to listen
    to there."""
    app = app_of(engine, issuer)
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(under("jobs/x", "claude", jwt(issuer, "erin"))) as erin,
    ):
        error = await miss(erin, LISTEN)
    assert error.message == plain(LISTEN)


async def test_listen_off_http_misses(engine, monkeypatch) -> None:
    """Over stdio there is no server address to give."""
    monkeypatch.setenv("HOTLINE_AGENT", "docs")
    app = create_app(config(engine))
    async with Client(app.server) as client:
        error = await miss(client, LISTEN)
    assert error.message == plain(LISTEN)


async def test_a_grant_is_only_its_tenants(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp({**DOCS, **ACME}) as docs,
    ):
        tenant, grant = grant_in((await listen(docs))["url"])
        listening = await app.resolve(Listening)
        elsewhere = await listening.take(DEFAULT_TENANT, grant)
        own = await listening.take(tenant, grant)
    assert tenant == "acme"
    assert elsewhere is None
    assert own is not None and own.tenant == "acme"


class Untouchable:
    """A store the test fails on any use of."""

    def __getattr__(self, name: str) -> Any:
        pytest.fail(f"the store was asked ({name})")


@pytest.mark.parametrize(
    ("tenant", "grant"),
    [
        (DEFAULT_TENANT, "lsn_zz"),
        (DEFAULT_TENANT, "ab" * 32),
        ("Bad Tenant", "lsn_" + "ab" * 32),
    ],
)
async def test_a_bad_grant_is_unknown_before_the_store(
    engine, tenant: str, grant: str
) -> None:
    app = create_app(config(engine))
    app.override(Store, Untouchable())
    assert await (await app.resolve(Listening)).take(tenant, grant) is None


# --- The listen socket (MCP-43, HTTP-8) ---

ALICE = {"Hotline-Agent": "alice"}
OPS = {"Hotline-Agent": "ops"}
SECRET = "the launch code is 7"
EXPIRED = "expired or used: read a2a://inbox/_listen again"
# What every frame tells its reader to do, plain and behind a gateway.
READ = "read a2a://inbox/next until its message is null"
READ_KB = "read kb+a2a://inbox/next until its message is null"
FAILED = "listening failed: read a2a://inbox/_listen again"


def path_of(url: str) -> str:
    """The path of a listen ``url``, which the socket opens."""
    assert url.startswith("ws://test/"), url
    return url.removeprefix("ws://test")


async def listened(client: Client, uri: str = LISTEN) -> str:
    """The path of a new listen address of ``client``'s inbox."""
    return path_of((await listen(client, uri))["url"])


async def mail(client: Client, to: str = "docs", **sent: Any) -> str:
    """A send of ``SECRET`` by ``client`` that returns at once: its task id."""
    done = await client.call_tool(
        "send_message", {"to": to, "message": SECRET, "wait_seconds": 0, **sent}
    )
    return done.structured_content["task_id"]


def renewing_fast(monkeypatch: pytest.MonkeyPatch) -> datetime:
    """Renewals every 0.05 s, on a clock held at a fixed time, which it returns."""
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(mail_module, "RENEW_LIVE", 0.05)
    monkeypatch.setattr(records_module, "clock", lambda: now)
    return now


async def status(client: Client, name: str = "docs") -> str:
    rows = json.loads(await read_text(client, "a2a://agents/_index.json"))
    [row] = [r for r in rows if r["uri"] == f"a2a://agents/default/{name}"]
    return row["_meta"]["io.kubed.hotline/status"]


@pytest.mark.parametrize(
    ("messages", "outcomes", "prefix", "frame"),
    [
        (2, 1, None, "2 messages and 1 outcome wait: " + READ),
        (0, 1, None, "1 outcome waits: " + READ),
        (1, 0, None, "1 message waits: " + READ),
        (3, 2, None, "3 messages and 2 outcomes wait: " + READ),
        (0, 0, None, None),
        (1, 0, "kb+", "1 message waits: " + READ_KB),
    ],
)
def test_open_frame_words(
    messages: int, outcomes: int, prefix: str | None, frame: str | None
) -> None:
    assert open_frame(messages, outcomes, prefix) == frame


async def test_a_message_wakes_the_socket(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
        served.mcp(ALICE, mode="legacy") as alice,
        socket(served.asgi, await listened(docs)) as ws,
    ):
        await ws.accepted()
        await ws.silent(0.2)
        await mail(alice)
        frame = await ws.text()
        await ws.silent(0.2)
    assert frame == f"Mail from alice: {READ}"


async def test_an_outcome_wakes_the_socket(engine) -> None:
    """MAIL-34: ``docs``'s own send, answered after its call returned."""
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
        served.mcp(OPS, mode="legacy") as ops,
        socket(served.asgi, await listened(docs)) as ws,
    ):
        await ws.accepted()
        await ws.silent(0.2)
        task_id = await mail(docs, to="ops")
        await mail(ops, to="docs", task_id=task_id)
        frame = await ws.text()
    assert frame == f"Your message to ops ended (completed): {READ}"


async def test_mail_waiting_at_open_is_counted(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
        served.mcp(ALICE, mode="legacy") as alice,
    ):
        path = await listened(docs)
        await mail(alice)
        await mail(alice)
        async with socket(served.asgi, path) as ws:
            await ws.accepted()
            opened = await ws.text()
            await mail(alice)
            frame = await ws.text()
    assert opened == f"2 messages wait: {READ}"
    assert frame == f"Mail from alice: {READ}"


async def test_nothing_waiting_sends_nothing_at_open(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
        socket(served.asgi, await listened(docs)) as ws,
    ):
        await ws.accepted()
        await ws.silent(0.2)


async def test_frames_carry_the_prefix(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp({**DOCS, **P}, mode="legacy") as docs,
        served.mcp(ALICE, mode="legacy") as alice,
    ):
        path = await listened(docs, PREFIX + LISTEN)
        async with socket(served.asgi, path) as ws:
            await ws.accepted()
            await ws.silent(0.2)
            await mail(alice)
            frame = await ws.text()
    assert frame == f"Mail from alice: {READ.replace('a2a:', PREFIX + 'a2a:')}"


async def test_a_shared_name_is_shown_in_full(engine) -> None:
    """MAIL-24: ``alice`` has two inboxes, so its mail names its full address, as
    the inbox folder does."""
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
        served.mcp(ALICE, mode="legacy") as alice,
        served.mcp({**ALICE, "Hotline-Client": "claude"}, mode="legacy"),
    ):
        async with socket(served.asgi, await listened(docs)) as ws:
            await ws.accepted()
            await ws.silent(0.2)
            await mail(alice)
            frame = await ws.text()
        rows = json.loads(await read_text(docs, "a2a://inbox/_index.json"))
    [shown] = [r["name"] for r in rows if r["uri"] != "a2a://inbox/next"]
    assert shown != "alice"
    assert frame == f"Mail from {shown}: {READ}"


async def test_only_this_inbox_wakes_the_socket(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
        served.mcp(ALICE, mode="legacy") as alice,
        served.mcp(OPS, mode="legacy"),
        served.mcp({**ALICE, **ACME}, mode="legacy") as acme_alice,
        served.mcp({**DOCS, **ACME}, mode="legacy"),
        served.mcp({**DOCS, "Hotline-Client": "claude"}, mode="legacy"),
    ):
        path = await listened(docs)
        async with socket(served.asgi, path) as ws:
            await ws.accepted()
            await ws.silent(0.2)
            await mail(alice, to="ops")
            await mail(acme_alice)
            await mail(alice, to="docs@claude")
            await mail(alice, to="docs@other")
            frame = await ws.text()
            await ws.silent(0.2)
    assert frame == f"Mail from alice: {READ}"


async def test_a_landing_with_no_message_sends_nothing(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
        served.mcp(ALICE, mode="legacy") as alice,
        socket(served.asgi, await listened(docs)) as ws,
    ):
        await ws.accepted()
        await ws.silent(0.2)
        bus = await app.resolve(Bus)
        await bus.publish(landed_topic(DEFAULT_TENANT, DOCS_ID), "tsk_unknown")
        await mail(alice)
        frame = await ws.text()
        await ws.silent(0.2)
    assert frame == f"Mail from alice: {READ}"


async def test_a_used_grant_closes_4001(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
    ):
        path = await listened(docs)
        async with socket(served.asgi, path) as ws:
            await ws.accepted()
        async with socket(served.asgi, path) as again:
            await again.accepted()
            closed = await again.closed()
    assert closed == (4001, EXPIRED)


async def test_a_changed_grant_closes_4001(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
    ):
        path = await listened(docs)
        last = "0" if path[-1] != "0" else "1"
        closes = []
        for changed in (path[:-1] + last, "/inbox/listen/default/lsn_x"):
            async with socket(served.asgi, changed) as ws:
                await ws.accepted()
                closes.append(await ws.closed())
    assert closes == [(4001, EXPIRED), (4001, EXPIRED)]


async def test_an_expired_grant_closes_4001(engine, monkeypatch) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
    ):
        path = await listened(docs)
        later = records_module.clock() + timedelta(seconds=61)
        monkeypatch.setattr(records_module, "clock", lambda: later)
        async with socket(served.asgi, path) as ws:
            await ws.accepted()
            closed = await ws.closed()
    assert closed == (4001, EXPIRED)


def failing(monkeypatch: pytest.MonkeyPatch, store: Store, method: str) -> None:
    """``store``'s ``method`` fails as a store that can't be reached does."""

    async def down(*args: Any, **kwargs: Any) -> Any:
        raise StoreUnavailable("the store at redis://db.example.com can't be reached")

    monkeypatch.setattr(store, method, down)


async def test_a_store_failure_at_open_closes_1011(engine, monkeypatch) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
    ):
        path = await listened(docs)
        failing(monkeypatch, await app.resolve(Store), "update")
        async with socket(served.asgi, path) as ws:
            await ws.accepted()
            closed = await ws.closed()
    assert closed == (1011, FAILED)


async def test_a_failed_listen_closes_1011_in_the_prefix(
    engine, monkeypatch, caplog
) -> None:
    """The open count reads the store after the grant is taken: its failure closes
    in the grant's prefix, and is logged by its type alone."""
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp({**DOCS, **P}, mode="legacy") as docs,
    ):
        path = await listened(docs, PREFIX + LISTEN)
        failing(monkeypatch, await app.resolve(Store), "get_many")
        with caplog.at_level(logging.WARNING, logger="kubed.hotline"):
            async with socket(served.asgi, path) as ws:
                await ws.accepted()
                closed = await ws.closed()
    assert closed == (1011, f"listening failed: read {PREFIX}a2a://inbox/_listen again")
    logged = [r.getMessage() for r in caplog.records if "listen" in r.getMessage()]
    assert any("StoreUnavailable" in line for line in logged), logged
    assert "db.example.com" not in caplog.text


async def test_two_sockets_on_one_inbox_both_hear(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
        served.mcp(ALICE, mode="legacy") as alice,
    ):
        first, second = await listened(docs), await listened(docs)
        async with (
            socket(served.asgi, first) as one,
            socket(served.asgi, second) as two,
        ):
            await one.accepted()
            await two.accepted()
            await two.silent(0.2)
            await mail(alice)
            frames = [await one.text(), await two.text()]
    assert frames == [f"Mail from alice: {READ}"] * 2


async def test_following_each_frame_reads_each_message_once(engine) -> None:
    """#212: two listeners of one inbox do what each frame says, to the letter, once
    three messages and an outcome have landed together: each is read once."""
    app = create_app(config(engine))
    given: list[str] = []

    async def follow(client: Client, frame: str) -> None:
        said = re.search(r": read (\S+) until its message is null$", frame)
        assert said is not None, frame
        while (read := json.loads(await read_text(client, said[1])))["message"]:
            given.append(read["message"]["task_id"])

    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
        served.mcp(ALICE, mode="legacy") as alice,
    ):
        first, second = await listened(docs), await listened(docs)
        waited = await mail(alice)
        async with (
            socket(served.asgi, first) as one,
            socket(served.asgi, second) as two,
        ):
            await one.accepted()
            await two.accepted()
            opened = [await one.text(), await two.text()]
            asked = await mail(docs, to="alice")
            await mail(alice, task_id=asked)
            landed = [await mail(alice) for _ in range(2)]
            frames = [await ws.text() for ws in (one, two) for _ in range(3)]
            for frame in [*opened, *frames]:
                await follow(docs, frame)
    assert sorted(given) == sorted([waited, asked, *landed])


async def test_the_name_is_live_while_the_socket_is_open(engine, monkeypatch) -> None:
    """MAIL-30: the read that gave the address keeps ``docs`` live 90 s; the socket's
    renewals keep it live past that."""
    now = renewing_fast(monkeypatch)
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
        served.mcp(ALICE, mode="legacy") as alice,
        socket(served.asgi, await listened(docs)) as ws,
    ):
        await ws.accepted()
        for later in (80, 160):
            then = now + timedelta(seconds=later)
            monkeypatch.setattr(records_module, "clock", lambda then=then: then)
            await ws.silent(0.2)
        seen = await status(alice)
    assert seen == "online"


async def test_a_closed_socket_leaves_nothing_running(engine, monkeypatch) -> None:
    """The epic's tests: a client that leaves, as uvicorn tells the handler at a
    stop (``1012``), ends the handler (the harness's check as the block ends), and
    with it the renewals and the subscription, so the name lapses 90 s after its
    last renewal. The bus's stop is ``test_a_closing_bus_closes_1001``'s."""
    now = renewing_fast(monkeypatch)
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
        served.mcp(ALICE, mode="legacy") as alice,
    ):
        async with socket(served.asgi, await listened(docs)) as ws:
            await ws.accepted()
            await ws.silent(0.2)
            await ws.disconnect(1012)
        later = now + timedelta(seconds=91)
        monkeypatch.setattr(records_module, "clock", lambda: later)
        lapsed = await status(alice)
        await asyncio.sleep(0.2)
        still = await status(alice)
        task_id = await mail(alice)
        taken = json.loads(await read_text(docs, "a2a://inbox/next"))
    assert (lapsed, still) == ("offline", "offline")
    assert taken["message"]["task_id"] == task_id


async def test_a_closing_bus_closes_1001(engine) -> None:
    """The server stops with the socket open, its bus closing under the listen: the
    close is in the grant's prefix, and the handler returns (the harness's check)."""
    app = create_app(config(engine))
    async with AsyncExitStack() as stack:
        served = await stack.enter_async_context(serving(app, OpenAIMock()))
        async with asyncio.timeout(ENDS):
            async with served.mcp({**DOCS, **P}, mode="legacy") as docs:
                path = await listened(docs, PREFIX + LISTEN)
            async with socket(served.asgi, path) as ws:
                await ws.accepted()
                await stack.aclose()
                closed = await ws.closed()
    assert closed == (1001, f"server stopping: read {PREFIX}a2a://inbox/_listen again")


async def test_a_socket_ends_after_an_hour(engine, monkeypatch) -> None:
    """The epic's: Hotline closes a socket at its first renewal past the hour, and
    its renewals end with it, so the name lapses 90 s after the last one."""
    now = renewing_fast(monkeypatch)

    def at(seconds: int) -> None:
        then = now + timedelta(seconds=seconds)
        monkeypatch.setattr(records_module, "clock", lambda: then)

    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
        served.mcp(ALICE, mode="legacy") as alice,
    ):
        async with socket(served.asgi, await listened(docs)) as ws:
            await ws.accepted()
            await ws.silent(0.2)
            at(3590)
            await ws.silent(0.2)
            at(3601)
            closed = await ws.closed()
        held = await status(alice)
        at(3601 + 91)
        lapsed = await status(alice)
        await asyncio.sleep(0.2)
        still = await status(alice)
    assert closed == (4002, "time is up: read a2a://inbox/_listen again")
    assert (held, lapsed, still) == ("online", "offline", "offline")


async def test_no_log_quotes_a_grant(engine, monkeypatch, caplog) -> None:
    """A read, an open, a frame, a used grant's and a changed grant's ``4001`` and a
    store failure's ``1011``, every logger at DEBUG: no record of Hotline's or
    kubed-mcp's quotes a grant, its digits or its SHA-256."""
    caplog.set_level(logging.DEBUG)
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
        served.mcp(ALICE, mode="legacy") as alice,
    ):
        path, failed_path = await listened(docs), await listened(docs)
        async with socket(served.asgi, path) as ws:
            await ws.accepted()
            await ws.silent(0.2)
            await mail(alice)
            await ws.text()
        async with socket(served.asgi, path) as used:
            await used.accepted()
            await used.closed()
        async with socket(served.asgi, path[:-1] + "x") as changed:
            await changed.accepted()
            await changed.closed()
        failing(monkeypatch, await app.resolve(Store), "update")
        async with socket(served.asgi, failed_path) as down:
            await down.accepted()
            closed = await down.closed()
    assert closed == (1011, FAILED)
    secrets = set()
    for grant in (path.rsplit("/", 1)[1], failed_path.rsplit("/", 1)[1]):
        secrets |= {grant, grant[4:], hashlib.sha256(grant.encode()).hexdigest()}
    # Hotline's and kubed-mcp's loggers (MCP-43): a third party's DEBUG, such as
    # the SSE transport's, logs the whole answer that carries the grant.
    logged = [
        r.getMessage() + (r.exc_text or "")
        for r in caplog.records
        if r.name.startswith("kubed.")
    ]
    assert not [line for line in logged if any(s in line for s in secrets)]
