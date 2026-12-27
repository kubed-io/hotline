"""The inbox as resources, read by name (MCP-19, MCP-39, MAIL-28, MAIL-29, MAIL-30):
``a2a://inbox``, the caller's open mail as a folder, ``a2a://inbox/{message_id}``,
one message by its task's id, and ``a2a://inbox/next``, which takes one and, with
``?wait=``, waits for one. Read over in-process HTTP, named by ``Hotline-Agent``."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastmcp import Client
from kubed.mcp.bus import Bus
from kubed.mcp.queue import Inbox
from kubed.mcp.store import Store, StoreConflict, StoreUnavailable

from kubed.hotline.domain import DEFAULT_TENANT, Person, SendRequest, TaskState
from kubed.hotline.hub import Hub, Inboxes, Mail, TaskRecords
from kubed.hotline.hub import mail as mail_module
from kubed.hotline.hub.records import box_name, clock, live_key, task_key
from tests.fakes import naming
from tests.test_library import ext_request, miss, read_text, two_connections

pytestmark = pytest.mark.unit

T = DEFAULT_TENANT
URL = "http://test/mcp"
VSCODE = "http://test/mcp?client=vscode"  # resources off: the resource tools (DLV-6)
INDEX_MD = "a2a://inbox/_index.md"
INDEX_JSON = "a2a://inbox/_index.json"
NEXT = "a2a://inbox/next"
TEMPLATE = "a2a://inbox/{message_id}"
DOCS = {"Hotline-Agent": "docs"}
ALICE = {"Hotline-Agent": "alice"}
SECRET_URL = "redis://user:pass@db:6379"
ENDS = 10.0


async def inboxed(app: Any, name: str = "docs") -> None:
    """``name``'s inbox, as a request by that name makes it (MAIL-23)."""
    await (await app.resolve(Inboxes)).touch(T, name)


async def send(client: Client, text: str, to: str = "docs") -> str:
    """A send by ``client`` to ``to``'s inbox; its task id."""
    done = await client.call_tool(
        "send_message", {"to": to, "message": text, "wait_seconds": 0}
    )
    return done.structured_content["task_id"]


async def read_json(client: Client, uri: str) -> Any:
    return json.loads(await read_text(client, uri))


def connections(app: Any, *headers: dict[str, str | None], url: str = URL) -> Any:
    """A client per ``headers``, each named by them (``tests.fakes.naming``), under
    one lifespan."""
    return two_connections(app, tuple(naming(h) for h in headers), url=url)


async def mail_rows(client: Client) -> list[dict[str, Any]]:
    """The folder's rows but ``next``'s, which is listed as every item is."""
    rows = await read_json(client, INDEX_JSON)
    return [row for row in rows if row["uri"] != NEXT]


def plain(uri: str) -> str:
    return f"Resource not found: '{uri}'"


async def test_the_inbox_lists_waiting_and_taken_mail(app) -> None:
    await inboxed(app)
    async with connections(app, ALICE, DOCS) as (alice, docs):
        first = await send(alice, "first words")
        second = await send(alice, "second words")
        await read_json(docs, NEXT)
        rows = await mail_rows(docs)
        index = await read_text(docs, INDEX_MD)
    context = rows[0]["_meta"]["io.kubed.hotline/context_id"]
    assert [(row["uri"], row["name"], row["description"]) for row in rows] == [
        (f"a2a://inbox/{first}", "alice", f"From alice (task {first}, working)."),
        (f"a2a://inbox/{second}", "alice", f"From alice (task {second}, submitted)."),
    ]
    assert rows[0]["_meta"] == {
        "io.kubed.hotline/from": "alice",
        "io.kubed.hotline/task_id": first,
        "io.kubed.hotline/context_id": context,
        "io.kubed.hotline/state": "working",
    }
    for text in (json.dumps(rows), index):
        assert "first words" not in text and "second words" not in text


async def test_a_taken_message_stays_readable_until_its_task_ends(app) -> None:
    await inboxed(app)
    async with connections(app, ALICE, DOCS) as (alice, docs):
        task_id = await send(alice, "hello docs")
        await read_json(docs, NEXT)
        uri = f"a2a://inbox/{task_id}"
        message = await read_json(docs, uri)
        await docs.call_tool(
            "send_message",
            {"to": "alice", "task_id": task_id, "message": "done", "wait_seconds": 0},
        )
        error = await miss(docs, uri)
    record = await (await app.resolve(TaskRecords)).get(T, task_id)
    assert record is not None and record.state == TaskState.COMPLETED
    assert message == {
        "id": task_id,
        "from": "alice",
        "task_id": task_id,
        "context_id": record.context_id,
        "text": "hello docs",
        "sender": None,
    }
    assert error.message == plain(uri)


async def test_a_message_and_its_row_show_who_signed_in(app, hub: Hub) -> None:
    """MCP-39: a message names its sender's sign-in, and its row the user name; a
    sender with none has a null ``sender`` and a row as before."""
    await inboxed(app)
    dana = Person(subject="u-1", username="dana")
    signed, unsigned = [
        (
            await hub.accept(
                T, "default/alice", SendRequest(to="docs", message="hi"), sender=who
            )
        ).record.task_id
        for who in (dana, None)
    ]
    async with connections(app, DOCS) as (docs,):
        rows = await mail_rows(docs)
        read = await read_json(docs, f"a2a://inbox/{unsigned}")
        taken = (await read_json(docs, NEXT))["message"]
    assert [row["description"] for row in rows] == [
        f"From alice, signed in as dana (task {signed}, submitted).",
        f"From alice (task {unsigned}, submitted).",
    ]
    assert (taken["task_id"], taken["sender"]) == (signed, dana.model_dump())
    assert read["sender"] is None


async def test_two_readers_never_get_one_message(app, hub: Hub, racy) -> None:
    await inboxed(app)
    sent = await hub.send(T, "alice", SendRequest(to="docs", message="hi"), wait=0)
    mail, records = await app.resolve(Mail), await app.resolve(TaskRecords)
    before = await records.get(T, sent.task_id)
    got = await asyncio.gather(mail.next(T, "docs"), mail.next(T, "docs"))
    after = await records.get(T, sent.task_id)
    given = [message for message, _ in got if message is not None]
    assert [message.task_id for message in given] == [sent.task_id]
    # The loser counts what waits unordered with the winner's move: 0 or 1 is right.
    [(_, lost)] = [(m, n) for m, n in got if m is None]
    assert lost in (0, 1)
    assert await mail.waiting(T, "docs") == 0
    assert before is not None and after is not None
    assert (after.state, after.version) == (TaskState.WORKING, before.version + 1)


async def test_next_skips_a_cancelled_message(app) -> None:
    await inboxed(app)
    async with connections(app, ALICE, DOCS) as (alice, docs):
        first = await send(alice, "first")
        second = await send(alice, "second")
        await alice.call_tool("cancel_task", {"task_id": first})
        given = await read_json(docs, NEXT)
        rows = await mail_rows(docs)
    inbox = await app.resolve(Inbox)
    assert (given["message"]["task_id"], given["message"]["text"]) == (second, "second")
    assert (given["uri"], given["waiting"]) == (f"a2a://inbox/{second}", 0)
    assert [row["uri"] for row in rows] == [f"a2a://inbox/{second}"]
    assert await inbox.size(box_name(T, "default/docs")) == 0


async def test_next_waits_for_mail(app) -> None:
    await inboxed(app)
    inboxes = await app.resolve(Inboxes)
    async with connections(app, ALICE, DOCS) as (alice, docs):
        reading = asyncio.create_task(read_json(docs, f"{NEXT}?wait=5"))
        await asyncio.sleep(0.2)
        live = await inboxes.live(T, ["docs"])
        task_id = await send(alice, "late")
        async with asyncio.timeout(2):
            given = await reading
    assert live == [True]
    assert (given["message"]["task_id"], given["message"]["text"]) == (task_id, "late")


async def test_a_short_wait_holds_the_name_for_its_own_wait(state) -> None:
    """A ``?wait=`` under ``hub.max_wait`` holds the name live for that wait and
    the read's own 90 seconds, never for ``hub.max_wait``."""
    app = state(max_wait=300)
    await inboxed(app)
    async with connections(app, DOCS) as (docs,):
        start = clock()
        given = await read_json(docs, f"{NEXT}?wait=200ms")
    stored = await (await app.resolve(Store)).get(live_key(T, "default/docs"))
    expiry = datetime.fromisoformat(stored)
    assert given == {"message": None, "uri": None, "waiting": 0}
    assert start + timedelta(seconds=90.19) <= expiry < start + timedelta(seconds=95)


async def test_a_waiting_read_renews_the_name_while_it_waits(
    app, monkeypatch: pytest.MonkeyPatch
) -> None:
    await inboxed(app)
    monkeypatch.setattr(mail_module, "RENEW_LIVE", 0.02)
    store = await app.resolve(Store)
    key = live_key(T, "default/docs")
    async with connections(app, DOCS) as (docs,):
        reading = asyncio.create_task(read_json(docs, f"{NEXT}?wait=200ms"))
        async with asyncio.timeout(0.15):  # the wait's first renewal
            while (first := await store.get(key)) is None:
                await asyncio.sleep(0.005)
        await asyncio.sleep(0.05)
        later = await store.get(key)
        still = not reading.done()
        await reading
    assert still  # the later value is a renewal, not the read after the wait
    assert datetime.fromisoformat(later) > datetime.fromisoformat(first)


async def test_two_waiting_readers_get_the_message_once(app) -> None:
    await inboxed(app)
    headers = (ALICE, DOCS, DOCS)
    async with connections(app, *headers) as (alice, one, two):
        reads = [
            asyncio.create_task(read_json(c, f"{NEXT}?wait=5")) for c in (one, two)
        ]
        await asyncio.sleep(0.2)
        task_id = await send(alice, "once")
        async with asyncio.timeout(ENDS):
            got = await asyncio.gather(*reads)
    messages = sorted((g["message"] or {}).get("task_id", "") for g in got)
    assert messages == sorted(["", task_id])
    # One landing wakes both; the loser's count may come before the winner's move.
    assert all(g["waiting"] in (0, 1) for g in got)
    assert await (await app.resolve(Mail)).waiting(T, "docs") == 0


async def test_an_unnamed_or_other_reader_misses(app) -> None:
    await inboxed(app)
    headers = (ALICE, {"Hotline-Agent": None}, {"Hotline-Agent": "bob"})
    async with connections(app, *headers) as (alice, nobody, bob):
        task_id = await send(alice, "for docs")
        uri = f"a2a://inbox/{task_id}"
        errors = [await miss(client, uri) for client in (nobody, bob)]
        taking = await miss(nobody, NEXT)
    assert [error.message for error in errors] == [plain(uri), plain(uri)]
    assert taking.message == plain(NEXT)


async def test_an_inbox_read_makes_the_name_live(app) -> None:
    await inboxed(app)
    inboxes = await app.resolve(Inboxes)
    before = await inboxes.live(T, ["docs"])
    async with connections(app, DOCS) as (docs,):
        await read_text(docs, INDEX_MD)
    assert (before, await inboxes.live(T, ["docs"])) == ([False], [True])


async def test_an_entry_with_no_task_is_skipped(app) -> None:
    await inboxed(app)
    inbox = await app.resolve(Inbox)
    box = box_name(T, "default/docs")
    await inbox.send(box, {"from": "ops/odd", "text": "no task"})
    async with connections(app, ALICE, DOCS) as (alice, docs):
        gone = await send(alice, "its task is gone")
        await (await app.resolve(Store)).delete(task_key(T, gone))
        given = await read_json(docs, NEXT)
    assert given == {"message": None, "uri": None, "waiting": 0}
    assert await inbox.size(box) == 0


async def test_a_folder_read_and_a_completion_are_the_callers_own(app) -> None:
    """Neither passes ``on_read_resource`` (quick-mcp#202): the hook scopes them."""
    await inboxed(app)
    headers = (ALICE, DOCS, {"Hotline-Agent": "bob"}, {"Hotline-Agent": None})
    read = {"uri": "a2a://inbox"}
    async with connections(app, *headers) as (alice, docs, *others):
        task_id = await send(alice, "hi")
        rows = await ext_request(docs, "resources/directory/read", **read)
        done = await docs.complete(
            {"type": "ref/resource", "uri": TEMPLATE},
            {"name": "message_id", "value": ""},
        )
        bob, nobody = others
        bobs = await ext_request(bob, "resources/directory/read", **read)
        with pytest.raises(Exception) as unnamed:
            await ext_request(nobody, "resources/directory/read", **read)
    assert [row["uri"] for row in rows["resources"]] == [
        f"a2a://inbox/{task_id}",
        NEXT,
    ]
    assert list(done.values) == [task_id]
    assert [row["uri"] for row in bobs["resources"]] == [NEXT]
    assert "Directory not found" in str(unnamed.value)


async def test_a_name_reads_its_inbox_through_read_resource(app) -> None:
    await inboxed(app)
    async with connections(app, ALICE, DOCS, url=VSCODE) as (alice, docs):
        task_id = await send(alice, "hi")
        read = await docs.call_tool("read_resource", {"uri": NEXT})
    assert json.loads(read.content[0].text)["message"]["task_id"] == task_id


async def test_a_bad_selection_is_refused_in_the_inbox_too(app) -> None:
    headers = ({**DOCS, "Hotline-Agents": "a,,="},)
    async with connections(app, *headers) as (docs,):
        with pytest.raises(Exception) as raised:
            await ext_request(docs, "resources/directory/read", uri="a2a://inbox")
    assert "Hotline-Agents item 2 '='" in str(raised.value)


@pytest.mark.parametrize(
    ("failure", "text"),
    [
        (StoreUnavailable(SECRET_URL), "Hotline's store can't be reached; try again."),
        (StoreConflict(SECRET_URL), "Hotline's store is busy; try again."),
    ],
)
async def test_a_store_failure_under_an_inbox_read_is_a_fixed_miss(
    app,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: Exception,
    text: str,
) -> None:
    async def fails(*args: Any, **kwargs: Any) -> Any:
        raise failure

    for name in ("listing", "message", "next"):
        monkeypatch.setattr(Mail, name, fails)
    # A ``?wait=`` read's store fails under its wait, inside the wait's task group.
    monkeypatch.setattr(Bus, "wait_for", fails)
    caplog.set_level(logging.DEBUG)
    uris = (INDEX_MD, "a2a://inbox/t-1", NEXT, f"{NEXT}?wait=1")
    async with connections(app, DOCS) as (docs,):
        errors = [await miss(docs, uri) for uri in uris]
    assert [e.message for e in errors] == [f"{plain(uri)}: {text}" for uri in uris]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert "user:pass" not in caplog.text and "db:6379" not in caplog.text


async def test_a_failure_after_the_take_still_gives_the_message(
    app, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Once ``next`` moved the task, nothing fails the read: the ack is logged by
    type, and the message goes out."""
    await inboxed(app)

    async def fails(*args: Any, **kwargs: Any) -> Any:
        raise StoreConflict(SECRET_URL)

    async with connections(app, ALICE, DOCS) as (alice, docs):
        task_id = await send(alice, "hi")
        monkeypatch.setattr(Inbox, "ack", fails)
        caplog.set_level(logging.WARNING)
        given = await read_json(docs, NEXT)
    [line] = [r for r in caplog.records if r.name == "kubed.hotline.hub.mail"]
    assert given["message"]["task_id"] == task_id
    assert line.getMessage() == "an a2a://inbox/next read didn't ack (StoreConflict)"
