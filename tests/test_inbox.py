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
from fastmcp.exceptions import ToolError
from kubed.mcp.bus import Bus
from kubed.mcp.queue import Inbox
from kubed.mcp.store import Store, StoreConflict, StoreUnavailable

from kubed.hotline.domain import DEFAULT_TENANT, Person, SendRequest, TaskState
from kubed.hotline.hub import Hub, Inboxes, Mail, TaskRecords
from kubed.hotline.hub import mail as mail_module
from kubed.hotline.hub.records import (
    box_name,
    clock,
    live_key,
    outcomes_key,
    task_key,
)
from tests.fakes import naming, until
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
TESTER = {"Hotline-Agent": "tester"}
BOB = {"Hotline-Agent": "bob"}
SECRET_URL = "redis://user:pass@db:6379"
# The identities of the test clients ``docs`` and ``tester`` (AUTH-3).
DOCS_ID, TESTER_ID = "default/docs@.other", "default/tester@.other"
ENDS = 10.0


async def inboxed(app: Any, name: str = "docs") -> None:
    """``name``'s inbox, as a request by a test client of that name makes it
    (MAIL-23): its identity, with no sign-in and the client ``other`` (AUTH-3)."""
    await (await app.resolve(Inboxes)).touch(T, f"default/{name}@.other")


async def send(client: Client, text: str, to: str = "docs") -> str:
    """A send by ``client`` to ``to``'s inbox; its task id."""
    done = await client.call_tool(
        "send_message", {"to": to, "message": text, "wait_seconds": 0}
    )
    return done.structured_content["task_id"]


async def mailed(client: Client, text: str = "ping") -> dict[str, Any]:
    """A send by ``client`` to ``docs``'s inbox that returns at once: its result."""
    done = await client.call_tool(
        "send_message", {"to": "docs", "message": text, "wait_seconds": 0}
    )
    return done.structured_content


async def answer(docs: Client, task_id: str, text: str = "done") -> None:
    """``docs`` answers ``tester``'s mail ``task_id`` (MAIL-33)."""
    await docs.call_tool(
        "send_message",
        {"to": "tester", "task_id": task_id, "message": text, "wait_seconds": 0},
    )


async def outcome(tester: Client, docs: Client) -> dict[str, Any]:
    """``tester``'s send to ``docs``, answered ``done`` after the send returned, so
    its end waits in ``tester``'s inbox (MAIL-34): the send's result."""
    sent = await mailed(tester)
    await answer(docs, sent["task_id"])
    return sent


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
    record = await (await app.resolve(TaskRecords)).get(T, first)
    assert record is not None
    assert [(row["uri"], row["name"], row["description"]) for row in rows] == [
        (f"a2a://inbox/{first}", "alice", f"From alice (task {first}, working)."),
        (f"a2a://inbox/{second}", "alice", f"From alice (task {second}, submitted)."),
    ]
    assert rows[0]["_meta"] == {
        "io.kubed.hotline/from": "alice",
        "io.kubed.hotline/task_id": first,
        "io.kubed.hotline/conversation_id": record.context_id,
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
        "conversation_id": record.context_id,
        "text": "hello docs",
        "needs_answer": True,
        "sender": None,
    }
    assert error.message == plain(uri)


async def test_a_received_conversation_is_the_senders_to_continue(app) -> None:
    """MCP-9: a send with the id of a conversation the caller was written in says whose
    it is, once its message is answered too. To anyone else, and for an id that isn't
    there, it is the plain refusal."""
    await inboxed(app)

    async def refused(client: Client, to: str, context_id: str) -> str:
        sent = {"to": to, "message": "new topic", "context_id": context_id}
        with pytest.raises(ToolError) as error:
            await client.call_tool("send_message", {**sent, "wait_seconds": 0})
        return str(error.value)

    def missing(context_id: str, to: str) -> str:
        return (
            f"Context '{context_id}' not found for agent '{to}'; "
            "omit context_id to start a new conversation."
        )

    async with connections(app, ALICE, DOCS, BOB) as (alice, docs, bob):
        task_id = await send(alice, "hello docs")
        theirs = (await read_json(docs, NEXT))["message"]["conversation_id"]
        waiting = await refused(docs, "alice", theirs)
        answer = {"to": "alice", "task_id": task_id, "message": "done"}
        await docs.call_tool("send_message", {**answer, "wait_seconds": 0})
        answered = await refused(docs, "alice", theirs)
        others = [
            (await refused(client, to, given), missing(given, to))
            for client, to, given in (
                (bob, "alice", theirs),
                (bob, "docs", theirs),
                (docs, "bob", theirs),
                (docs, "alice", "ctx_nobody"),
            )
        ]
    assert (
        waiting
        == answered
        == (
            f"Context '{theirs}' belongs to 'alice', who wrote to you in it; "
            "omit context_id: a new message needs none."
        )
    )
    for got, plainly in others:
        assert got == plainly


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
    got = await asyncio.gather(mail.next(T, DOCS_ID), mail.next(T, DOCS_ID))
    after = await records.get(T, sent.task_id)
    given = [message for message, _ in got if message is not None]
    assert [message.task_id for message in given] == [sent.task_id]
    # The loser counts what waits unordered with the winner's move: 0 or 1 is right.
    [(_, lost)] = [(m, n) for m, n in got if m is None]
    assert lost in (0, 1)
    assert await mail.waiting(T, DOCS_ID) == 0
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
    assert await inbox.size(box_name(T, DOCS_ID)) == 0


async def test_next_waits_for_mail(app) -> None:
    await inboxed(app)
    inboxes = await app.resolve(Inboxes)
    async with connections(app, ALICE, DOCS) as (alice, docs):
        reading = asyncio.create_task(read_json(docs, f"{NEXT}?wait=60"))

        async def waits() -> bool:
            return await inboxes.live(T, [DOCS_ID]) == [True]

        await until(waits, timeout=ENDS)
        assert not reading.done()
        task_id = await send(alice, "late")
        async with asyncio.timeout(ENDS):
            given = await reading
    assert (given["message"]["task_id"], given["message"]["text"]) == (task_id, "late")


async def test_a_short_wait_holds_the_name_for_its_own_wait(state) -> None:
    """A ``?wait=`` under ``hub.max_wait`` holds the name live for that wait and
    the read's own 90 seconds, never for ``hub.max_wait``."""
    app = state(max_wait=300)
    await inboxed(app)
    async with connections(app, DOCS) as (docs,):
        start = clock()
        given = await read_json(docs, f"{NEXT}?wait=200ms")
    stored = await (await app.resolve(Store)).get(live_key(T, DOCS_ID))
    expiry = datetime.fromisoformat(stored)
    assert given == {"message": None, "uri": None, "waiting": 0}
    assert start + timedelta(seconds=90.19) <= expiry < start + timedelta(seconds=95)


async def test_a_waiting_read_renews_the_name_while_it_waits(
    app, monkeypatch: pytest.MonkeyPatch
) -> None:
    await inboxed(app)
    monkeypatch.setattr(mail_module, "RENEW_LIVE", 0.02)
    store = await app.resolve(Store)
    key = live_key(T, DOCS_ID)
    async with connections(app, ALICE, DOCS) as (alice, docs):
        reading = asyncio.create_task(read_json(docs, f"{NEXT}?wait=60"))

        async def held(than: str | None = None) -> bool:
            return await store.get(key) not in (None, than)

        await until(held, timeout=ENDS)
        first = await store.get(key)
        await until(lambda: held(first), timeout=ENDS)
        later = await store.get(key)
        still = not reading.done()
        await send(alice, "ends the wait")
        async with asyncio.timeout(ENDS):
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
    assert await (await app.resolve(Mail)).waiting(T, DOCS_ID) == 0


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
    before = await inboxes.live(T, [DOCS_ID])
    async with connections(app, DOCS) as (docs,):
        await read_text(docs, INDEX_MD)
    assert (before, await inboxes.live(T, [DOCS_ID])) == ([False], [True])


async def test_an_entry_with_no_task_is_skipped(app) -> None:
    await inboxed(app)
    inbox = await app.resolve(Inbox)
    box = box_name(T, DOCS_ID)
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
    # The connection makes its own inbox: its client is ``vscode`` (AUTH-4).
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


# -- outcomes: the ends of the caller's own sends that no call returned (MAIL-34) --


def an_outcome(sent: dict[str, Any], state: str, text: str) -> dict[str, Any]:
    """The outcome of ``tester``'s send ``sent`` to ``docs`` (MCP-39)."""
    task_id = sent["task_id"]
    return {
        "id": task_id,
        "from": "docs",
        "task_id": task_id,
        "context_id": sent["context_id"],
        "state": state,
        "text": text,
    }


async def test_an_outcome_is_listed_before_the_messages(app) -> None:
    await inboxed(app)
    await inboxed(app, "tester")
    async with connections(app, TESTER, DOCS, BOB) as (tester, docs, bob):
        message = await send(bob, "hi", to="tester")
        task_id = (await outcome(tester, docs))["task_id"]
        rows = await mail_rows(tester)
    assert [(row["uri"], row["name"], row["description"]) for row in rows] == [
        (
            f"a2a://inbox/{task_id}",
            "docs",
            f"Outcome from docs (task {task_id}, completed).",
        ),
        (f"a2a://inbox/{message}", "bob", f"From bob (task {message}, submitted)."),
    ]
    assert rows[0]["_meta"]["io.kubed.hotline/state"] == "completed"


# Each part of the listing is capped apart (MCP-39): ``INBOX_ROWS`` is 2 here.


async def test_a_full_outcome_list_still_lists_the_mail(app, monkeypatch) -> None:
    monkeypatch.setattr(mail_module, "INBOX_ROWS", 2)
    await inboxed(app)
    await inboxed(app, "tester")
    async with connections(app, TESTER, DOCS, BOB) as (tester, docs, bob):
        first = (await outcome(tester, docs))["task_id"]
        second = (await outcome(tester, docs))["task_id"]
        message = await send(bob, "hi", to="tester")
        rows = await mail_rows(tester)
        index = await read_text(tester, INDEX_MD)
    expected = [f"a2a://inbox/{i}" for i in (first, second, message)]
    assert [row["uri"] for row in rows] == expected
    assert [uri for uri in expected if uri in index] == expected


async def test_each_part_of_the_listing_is_capped_apart(app, monkeypatch) -> None:
    monkeypatch.setattr(mail_module, "INBOX_ROWS", 2)
    await inboxed(app)
    await inboxed(app, "tester")
    async with connections(app, TESTER, DOCS, BOB) as (tester, docs, bob):
        first = (await outcome(tester, docs))["task_id"]
        second = (await outcome(tester, docs))["task_id"]
        oldest = await send(bob, "one", to="tester")
        older = await send(bob, "two", to="tester")
        await send(bob, "three", to="tester")
        rows = await mail_rows(tester)
    assert [row["uri"] for row in rows] == [
        f"a2a://inbox/{i}" for i in (first, second, oldest, older)
    ]


async def test_an_inbox_with_no_outcomes_lists_its_oldest_messages(
    app, monkeypatch
) -> None:
    monkeypatch.setattr(mail_module, "INBOX_ROWS", 2)
    await inboxed(app)
    async with connections(app, ALICE, DOCS) as (alice, docs):
        oldest = await send(alice, "one")
        older = await send(alice, "two")
        await send(alice, "three")
        rows = await mail_rows(docs)
    assert [row["uri"] for row in rows] == [
        f"a2a://inbox/{oldest}",
        f"a2a://inbox/{older}",
    ]


async def test_an_outcome_reads_as_its_end(app) -> None:
    """Completed, it reads the answer; refused, the reason; expired, the failure."""
    import httpx2

    await inboxed(app)
    async with connections(app, TESTER, DOCS) as (tester, docs):
        done = await outcome(tester, docs)
        refused, expired = await mailed(tester, "refuse"), await mailed(tester, "lapse")
        web = httpx2.ASGITransport(app=app.server.http_app())
        async with httpx2.AsyncClient(transport=web, base_url="http://test") as http:
            reply = await http.post(
                "/inbox/refuse",
                json={"task_id": refused["task_id"], "reason": "not mine"},
                headers=DOCS,
            )
            assert reply.status_code == 200
        await (await app.resolve(Mail)).expire(T, expired["task_id"], DOCS_ID)
        got = [
            await read_json(tester, f"a2a://inbox/{sent['task_id']}")
            for sent in (done, refused, expired)
        ]
    assert got == [
        an_outcome(done, "completed", "done"),
        an_outcome(refused, "rejected", "not mine"),
        an_outcome(expired, "failed", "not read by docs"),
    ]


async def test_next_gives_an_outcome_once_and_first(app) -> None:
    await inboxed(app)
    await inboxed(app, "tester")
    async with connections(app, TESTER, DOCS, BOB) as (tester, docs, bob):
        message = await send(bob, "hi", to="tester")
        sent = await outcome(tester, docs)
        given = [await read_json(tester, NEXT) for _ in range(3)]
        rows = await mail_rows(tester)
        uri = f"a2a://inbox/{sent['task_id']}"
        error = await miss(tester, uri)
    record = await (await app.resolve(TaskRecords)).get(T, message)
    assert given[0] == {
        "message": an_outcome(sent, "completed", "done"),
        "uri": uri,
        "waiting": 1,
    }
    assert [(g["uri"], g["waiting"]) for g in given[1:]] == [
        (f"a2a://inbox/{message}", 0),
        (None, 0),
    ]
    assert [row["uri"] for row in rows] == [f"a2a://inbox/{message}"]
    assert error.message == plain(uri)
    assert record is not None and record.state == TaskState.WORKING


async def test_two_reads_of_next_never_share_an_outcome(app, racy) -> None:
    await inboxed(app)
    async with connections(app, TESTER, TESTER, DOCS) as (one, two, docs):
        task_id = (await outcome(one, docs))["task_id"]
        got = await asyncio.gather(read_json(one, NEXT), read_json(two, NEXT))
    assert sorted(g["uri"] or "" for g in got) == ["", f"a2a://inbox/{task_id}"]


async def test_a_waiting_next_wakes_for_an_outcome(app) -> None:
    await inboxed(app)
    inboxes = await app.resolve(Inboxes)
    async with connections(app, TESTER, DOCS) as (tester, docs):
        sent = await mailed(tester)
        reading = asyncio.create_task(read_json(tester, f"{NEXT}?wait=60"))

        async def waits() -> bool:
            # A send keeps no name live: only the wait's renewal (``Mail._arriving``)
            # makes ``tester`` live before the read answers.
            return await inboxes.live(T, [TESTER_ID]) == [True]

        await until(waits, timeout=ENDS)
        assert not reading.done()
        await answer(docs, sent["task_id"])
        # A real-time contract: the read answers well under its minute.
        async with asyncio.timeout(ENDS):
            given = await reading
    assert given == {
        "message": an_outcome(sent, "completed", "done"),
        "uri": f"a2a://inbox/{sent['task_id']}",
        "waiting": 0,
    }


async def test_an_expired_outcomes_task_is_neither_listed_nor_given(app) -> None:
    """Review Focus 4: ``hub.task_ttl`` took the task; its id goes from the list."""
    await inboxed(app)
    store = await app.resolve(Store)
    async with connections(app, TESTER, DOCS) as (tester, docs):
        task_id = (await outcome(tester, docs))["task_id"]
        await store.delete(task_key(T, task_id))
        rows = await mail_rows(tester)
        given = await read_json(tester, NEXT)
    assert rows == []
    assert given == {"message": None, "uri": None, "waiting": 0}
    assert await store.get(outcomes_key(T, TESTER_ID)) is None


async def test_a_name_that_mails_itself(app) -> None:
    """Review Focus 5: its message reads as a message while open, and its end as an
    outcome after."""
    await inboxed(app)
    async with connections(app, DOCS) as (docs,):
        sent = await mailed(docs, "note to self")
        uri = f"a2a://inbox/{sent['task_id']}"
        before = await read_json(docs, uri)
        await docs.call_tool(
            "send_message",
            {"to": "docs", "task_id": sent["task_id"], "message": "noted"},
        )
        after = await read_json(docs, uri)
    assert before == {
        "id": sent["task_id"],
        "from": "docs",
        "task_id": sent["task_id"],
        "conversation_id": sent["context_id"],
        "text": "note to self",
        "needs_answer": True,
        "sender": None,
    }
    assert after == an_outcome(sent, "completed", "noted")
