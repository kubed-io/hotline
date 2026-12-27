"""Who am I (MCP-40): ``a2a://agents/_me``, the caller's tenant, name, address, who
signed in and how many messages wait for it. Read over in-process HTTP, named by
``Hotline-Agent``; who signed in is ``tests/test_signin.py``'s."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from kubed.mcp.store import StoreConflict, StoreUnavailable

from kubed.hotline.hub import Inboxes, Mail
from tests.test_inbox import (
    ALICE,
    DOCS,
    DOCS_ID,
    SECRET_URL,
    TESTER,
    VSCODE,
    connections,
    inboxed,
    mail_rows,
    outcome,
    plain,
    read_json,
    send,
)
from tests.test_library import miss
from tests.test_visibility import NO_NAME, NOT_JOINED_TEXT

pytestmark = pytest.mark.unit

ME = "a2a://agents/_me"
AGENTS_INDEX = "a2a://agents/_index.json"
STATUS = "io.kubed.hotline/status"
ACME = {"Hotline-Tenant": "acme"}


async def test_me_names_the_caller(app) -> None:
    await inboxed(app)
    async with connections(app, ALICE, DOCS) as (alice, docs):
        await send(alice, "one")
        await send(alice, "two")
        me = await read_json(docs, ME)
    assert me == {
        "tenant": "default",
        "name": "docs",
        "address": "docs",
        "sender": None,
        "waiting": 2,
    }


async def test_me_counts_only_waiting_mail(app) -> None:
    """MAIL-28, MAIL-29: a taken message is listed but no longer waits, and one its
    sender cancelled is neither."""
    await inboxed(app)
    async with connections(app, ALICE, DOCS) as (alice, docs):
        await send(alice, "taken")
        cancelled = await send(alice, "cancelled")
        await send(alice, "waits")
        taken = (await read_json(docs, "a2a://inbox/next"))["message"]["task_id"]
        await alice.call_tool("cancel_task", {"task_id": cancelled})
        me = await read_json(docs, ME)
        rows = await read_json(docs, "a2a://inbox/_index.json")
    assert me["waiting"] == 1
    assert f"a2a://inbox/{taken}" in [row["uri"] for row in rows]


async def test_me_does_not_count_an_outcome(app) -> None:
    """MAIL-34: an outcome is listed in the inbox, and never waits."""
    await inboxed(app)
    async with connections(app, TESTER, DOCS) as (tester, docs):
        task_id = (await outcome(tester, docs))["task_id"]
        me = await read_json(tester, ME)
        rows = await mail_rows(tester)
    assert me["waiting"] == 0
    assert [row["uri"] for row in rows] == [f"a2a://inbox/{task_id}"]


async def test_me_with_no_name(app) -> None:
    async with connections(app, NO_NAME) as (nobody,):
        me = await read_json(nobody, ME)
    assert me == {
        "tenant": "default",
        "name": None,
        "address": None,
        "sender": None,
        "waiting": 0,
        "text": NOT_JOINED_TEXT,
    }


async def test_me_is_the_callers_own(app) -> None:
    """Only the caller's own inbox, in the request's tenant."""
    await inboxed(app)
    await (await app.resolve(Inboxes)).touch("acme", DOCS_ID)
    headers = (ALICE, DOCS, {**ALICE, **ACME}, {**DOCS, **ACME})
    async with connections(app, *headers) as (alice, docs, acme_alice, acme_docs):
        await send(alice, "one")
        await send(alice, "two")
        await send(acme_alice, "three")
        got = [await read_json(client, ME) for client in (alice, docs, acme_docs)]
    assert [me["waiting"] for me in got] == [0, 2, 1]
    assert got[2] == {
        "tenant": "acme",
        "name": "docs",
        "address": "docs",
        "sender": None,
        "waiting": 1,
    }


async def test_me_shows_a_namespaced_name(app) -> None:
    async with connections(app, {"Hotline-Agent": "team/docs"}) as (docs,):
        me = await read_json(docs, ME)
    assert (me["name"], me["address"]) == ("team/docs", "team/docs")


async def test_a_configured_agents_name_reads_no_mail(app) -> None:
    """MAIL-15: a configured agent's name has no inbox, and reads waiting 0."""
    async with connections(app, {"Hotline-Agent": "assistant"}) as (assistant,):
        me = await read_json(assistant, ME)
    assert (me["name"], me["waiting"]) == ("assistant", 0)


async def test_me_is_never_listed(app) -> None:
    async with connections(app, DOCS) as (docs,):
        rows = await read_json(docs, AGENTS_INDEX)
        listed = await docs.list_resources()
    assert not [row for row in rows if row["uri"].endswith("_me")]
    assert not [r for r in listed if str(r.uri).endswith("_me")]


async def test_the_agents_folder_points_to_me(app) -> None:
    async with connections(app, DOCS) as (docs,):
        listed = await docs.list_resources()
    [folder] = [r for r in listed if str(r.uri) == "a2a://agents"]
    assert "_me in this folder" in folder.description
    assert "a2a://" not in folder.description


async def test_reading_me_keeps_no_name_live(app) -> None:
    """MAIL-30: ``_me`` is no read of the inbox, so ``docs``'s row stays offline."""
    await inboxed(app)
    async with connections(app, ALICE, DOCS) as (alice, docs):
        await read_json(docs, ME)
        rows = await read_json(alice, AGENTS_INDEX)
    [row] = [row for row in rows if row["uri"] == "a2a://agents/default/docs"]
    assert row["_meta"][STATUS] == "offline"


async def test_me_through_read_resource(app) -> None:
    """DLV-6: a client with resources off reads ``_me`` through the tool."""
    # The connection makes its own inbox: its client is ``vscode`` (AUTH-4).
    async with connections(app, ALICE, DOCS, url=VSCODE) as (alice, docs):
        await send(alice, "hi")
        read = await docs.call_tool("read_resource", {"uri": ME})
        direct = await read_json(docs, ME)
    assert json.loads(read.content[0].text) == direct


async def test_a_bad_selection_is_refused_on_me(app) -> None:
    async with connections(app, {**DOCS, "Hotline-Agents": "a,,="}) as (docs,):
        error = await miss(docs, ME)
    assert "Hotline-Agents item 2 '='" in error.message


@pytest.mark.parametrize(
    ("failure", "text"),
    [
        (StoreUnavailable(SECRET_URL), "Hotline's store can't be reached; try again."),
        (StoreConflict(SECRET_URL), "Hotline's store is busy; try again."),
    ],
)
async def test_a_store_failure_under_me_is_a_fixed_miss(
    app,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: Exception,
    text: str,
) -> None:
    async def fails(*args: Any, **kwargs: Any) -> Any:
        raise failure

    monkeypatch.setattr(Mail, "waiting", fails)
    caplog.set_level(logging.DEBUG)
    async with connections(app, DOCS) as (docs,):
        error = await miss(docs, ME)
    assert error.message == f"{plain(ME)}: {text}"
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert "user:pass" not in caplog.text and "db:6379" not in caplog.text
