"""The catalog reader (BCK-40): one read of a catalog into its source's stored set, and
the Docket timer that carries the reads. The peer is a small Starlette app behind the
shared client; the timer runs over ``tests.fakes``' ``FakeDocket``."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import anyio
import httpx2
import pytest
from kubed.mcp.tasks import Docket
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from kubed.hotline.backends import BackendConfig
from kubed.hotline.backends.live import LiveAgent
from kubed.hotline.config import HotlineConfig
from kubed.hotline.hub import Catalogs, LiveRecords, work
from kubed.hotline.hub.records import live_read_key
from kubed.hotline.main import build, create_app
from tests.fakes import FakeDocket, load_file
from tests.mock_backends import client_for

pytestmark = pytest.mark.unit

PATH = "/.well-known/ai-catalog.json"
A2A = "application/a2a-agent-card+json"
CARD = "https://agents.example.com/a/card.json"
KEY = "l:research:read"
LOGGER = "kubed.hotline.hub.catalogs"


def document(*entries: dict[str, Any], version: Any = "0.9") -> JSONResponse:
    return JSONResponse({"specVersion": version, "entries": list(entries)})


SUMMARIZER = {"identifier": "urn:air:x:research/summarizer", "type": A2A, "url": CARD}


@asynccontextmanager
async def reading(
    tmp_path: Any,
    answer: Any,
    engine: dict[str, Any] | None = None,
    timeout: float = 5.0,
    **catalog: Any,
) -> AsyncIterator[SimpleNamespace]:
    """An app with the catalog ``research`` (its token ``env://CAT_TOKEN``, which is
    ``cat-token``) on a backend of ``timeout``, whose peer answers ``PATH`` with
    ``answer``: a response, or a coroutine function giving one. It yields the app's
    ``catalogs`` and ``records``, its fake ``docket``, and each request ``seen``."""
    backend = {"name": "r", "kind": "a2a", "card_url": "{card}", "timeout": timeout}
    auth = {"type": "bearer", "token": "env://CAT_TOKEN"}
    url = "https://agents.example.com" + PATH
    entry = {"name": "research", "url": url, "auth": auth, "backend": "r", **catalog}
    config = {**(engine or {}), "backends": [backend], "catalogs": [entry]}
    app = build(load_file(tmp_path, json.dumps(config), CAT_TOKEN="cat-token"))
    docket = FakeDocket()
    app.override(Docket, docket)
    seen: list[Request] = []

    async def serve(request: Request) -> Response:
        seen.append(request)
        return answer if isinstance(answer, Response) else await answer()

    async with client_for(Starlette(routes=[Route(PATH, serve)]), True) as client:
        app.override(httpx2.AsyncClient, client)
        catalogs, records = await app.resolve(Catalogs), await app.resolve(LiveRecords)
        yield SimpleNamespace(
            catalogs=catalogs, records=records, docket=docket, seen=seen
        )


def lines(caplog: pytest.LogCaptureFixture, level: int = logging.WARNING) -> list[str]:
    records = caplog.get_records("call")
    return [r.getMessage() for r in records if (r.name, r.levelno) == (LOGGER, level)]


def unread(kind: str) -> list[str]:
    """The one WARNING of a failed read, which names no URL (BCK-40)."""
    return [f"catalog research: not read ({kind})"]


async def test_a_read_writes_the_set_and_sends_the_catalogs_own_auth(
    tmp_path, engine
) -> None:
    async with reading(tmp_path, document(SUMMARIZER), engine) as read:
        assert await read.catalogs.read("research") is True
        assert [a.name for a in await read.records.read("research")] == ["summarizer"]
        assert await read.catalogs.read("research") is False
    (request, _) = read.seen
    assert (request.method, request.url.path) == ("GET", PATH)
    assert request.headers["authorization"] == "Bearer cat-token"
    assert request.headers["accept"] == "application/ai-catalog+json, application/json"


async def test_a_read_that_skips_logs_the_counts(tmp_path, engine, caplog) -> None:
    mcp = {"type": "application/mcp-server+json", "url": CARD, "displayName": "M"}
    caplog.set_level(logging.INFO, logger=LOGGER)
    async with reading(tmp_path, document(mcp, SUMMARIZER), engine) as read:
        assert await read.catalogs.read("research") is True
    assert lines(caplog, logging.INFO) == ["catalog research: skipped type 1"]


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (Response(status_code=302, headers={"location": CARD}), "HTTP 302"),
        (Response(b"<html>", media_type="text/html"), "NotJson"),
        (document(SUMMARIZER, version="latest"), "NotACatalog"),
    ],
)
async def test_a_failed_read_keeps_the_stored_set(
    tmp_path, caplog, answer: Response, kind: str
) -> None:
    kept = [LiveAgent(name="kept", backend="r", params={"card": CARD})]
    async with reading(tmp_path, answer) as read:
        await read.records.replace("research", kept)
        assert await read.catalogs.read("research") is False
        assert list(await read.records.read("research")) == kept
    assert lines(caplog) == unread(kind)


async def test_a_body_past_one_mib_is_refused_part_way(tmp_path, caplog) -> None:
    yielded: list[int] = []

    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(128):  # 2 MiB in 16 KiB chunks
            yielded.append(1)
            yield b" " * 16384

    async def answer() -> Response:
        return StreamingResponse(chunks(), media_type="application/json")

    async with reading(tmp_path, answer) as read:
        assert await read.catalogs.read("research") is False
    assert lines(caplog) == unread("TooLarge")
    assert len(yielded) < 128


async def test_a_read_past_its_timeout_fails(tmp_path, caplog) -> None:
    async def answer() -> Response:
        await anyio.sleep(5)
        return document(SUMMARIZER)

    async with reading(tmp_path, answer, timeout=0.2) as read:
        with anyio.fail_after(1):
            assert await read.catalogs.read("research") is False
    assert lines(caplog) == unread("TimeoutError")


async def test_a_missing_token_sends_nothing(tmp_path, caplog) -> None:
    auth = {"type": "bearer", "token": "env://MISSING"}
    async with reading(tmp_path, document(SUMMARIZER), auth=auth) as read:
        assert await read.catalogs.read("research") is False
    assert (read.seen, lines(caplog)) == ([], unread("NoCredential"))


async def test_run_arms_the_next_read_after_a_failure_too(tmp_path) -> None:
    async with reading(tmp_path, Response(status_code=500)) as read:
        await read.catalogs.run("gone")  # undeclared here: reads and arms nothing
        assert (read.seen, read.docket.replaced) == ([], [])
        before = datetime.now(UTC)
        await read.catalogs.run("research")
        after = datetime.now(UTC)
    assert read.docket.replaced == [(KEY, ("research",))]
    every = timedelta(seconds=300)
    assert before + every <= read.docket.whens[KEY] <= after + every
    assert read.docket.timers[KEY][0] is work.read_catalog
    assert work.read_catalog in work.WORK


async def test_arm_adds_one_timer_per_catalog(tmp_path) -> None:
    async with reading(tmp_path, document()) as read:
        await read.catalogs.arm()
        await read.catalogs.arm()
    assert read.docket.added == [(KEY, ("research",))] * 2
    assert read.docket.replaced == []


def test_live_read_key_is_the_catalogs() -> None:
    assert live_read_key("research") == KEY
    with pytest.raises(ValueError):
        live_read_key("a:b")


async def test_a_backend_with_no_timeout_still_boots() -> None:
    """A plugin's entry may have no ``timeout``: only a catalog's own is read."""
    app = create_app({})
    bare = [BackendConfig(name="b", kind="bare")]
    app.override(HotlineConfig, app.config.model_copy(update={"backends": bare}))
    assert isinstance(await app.resolve(Catalogs), Catalogs)
