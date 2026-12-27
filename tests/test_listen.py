"""Listening on request (MCP-43): ``a2a://inbox/_listen`` answers a one-use WebSocket
address for the caller's inbox, and the grant in it is taken once. Read over
in-process HTTP (``tests/served.py``); off HTTP (stdio) there is no address."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastmcp import Client
from kubed.mcp.store import Store

from kubed.hotline.domain import DEFAULT_TENANT
from kubed.hotline.hub import Listening
from kubed.hotline.hub import records as records_module
from kubed.hotline.main import create_app
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, config, serving
from tests.signin import Issuer, issuer_fixture  # noqa: F401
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
