"""The inbox as resources (MCP-19, MCP-32, MCP-34, MBR-7): ``a2a://inbox``, the
member's mail as a folder, ``a2a://inbox/{message_id}``, one message, and
``a2a://inbox/_next``, the cursor. Read over in-process HTTP with the member's
headers, because the member is the point."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from fastmcp import Client
from kubed.mcp import QuickMCP, ToolError
from kubed.mcp.protocol import INVALID_PARAMS, MCPError
from kubed.mcp.queue import Inbox
from kubed.mcp.store import StoreConflict, StoreUnavailable

from kubed.hotline.domain import DEFAULT_TENANT, TaskState
from kubed.hotline.hub import Mail, TaskRecords
from kubed.hotline.hub.member_records import box_name
from tests.test_library import ext_request, miss, read_text
from tests.test_visibility import KEY_HEADER, TOKEN_HEADER, joined_member, over_http

pytestmark = pytest.mark.unit

INDEX_MD = "a2a://inbox/_index.md"
INDEX_JSON = "a2a://inbox/_index.json"
TEMPLATE = "a2a://inbox/{message_id}"
VSCODE = "http://test/mcp?client=vscode"  # resources off: the resource tools (DLV-6)
SECRET_URL = "redis://user:pass@db:6379"


def headers_of(member: Any, token: str | None = None) -> dict[str, str]:
    return {
        KEY_HEADER: member.member_key,
        TOKEN_HEADER: member.member_token if token is None else token,
    }


@asynccontextmanager
async def mailed(
    mcp: QuickMCP, *texts: str, to: str = "ops/x"
) -> AsyncIterator[list[str]]:
    """Each of ``texts`` sent to ``to`` by an anonymous client, inside a served app;
    yields the task ids."""
    async with over_http(mcp) as sender:
        sent = []
        for text in texts:
            done = await sender.call_tool(
                "send_message", {"to": to, "message": text, "wait_seconds": 0}
            )
            sent.append(done.structured_content["task_id"])
        yield sent


async def ids_of(mcp: QuickMCP, member: Any) -> list[str]:
    """The ids in the member's box, oldest first."""
    mail = await mcp.resolve(Mail)
    return [m["id"] for m in await mail.peek(DEFAULT_TENANT, member.member_key)]


async def completed_ids(client: Client) -> list[str]:
    done = await client.complete(
        {"type": "ref/resource", "uri": TEMPLATE}, {"name": "message_id", "value": ""}
    )
    return list(done.values)


def plain(uri: str) -> str:
    return f"Resource not found: '{uri}'"


# --- The folder and one message (MCP-19) ---


async def test_the_folder_lists_the_mail_without_its_text(mcp) -> None:
    member = await joined_member(mcp)
    async with mailed(mcp, "hi there") as [task_id]:
        [message_id] = await ids_of(mcp, member)
        async with over_http(mcp, headers_of(member)) as client:
            index = await read_text(client, INDEX_MD)
            rows = json.loads(await read_text(client, INDEX_JSON))
    assert f"a2a://inbox/{message_id}: From anonymous (task {task_id})." in index
    assert TEMPLATE in index  # the template line
    assert "_next" not in index
    assert "hi there" not in index and "hi there" not in json.dumps(rows)
    [row] = rows
    assert row["uri"] == f"a2a://inbox/{message_id}"
    assert row["name"] == "anonymous"
    assert row["mimeType"] == "application/json"
    meta = row["_meta"]
    assert meta["io.kubed.hotline/from"] == "anonymous"
    assert meta["io.kubed.hotline/task_id"] == task_id
    assert meta["io.kubed.hotline/context_id"]


async def test_reading_a_message_acks_and_starts_nothing(mcp) -> None:
    member = await joined_member(mcp)
    async with mailed(mcp, "hi") as [task_id]:
        [message_id] = await ids_of(mcp, member)
        uri = f"a2a://inbox/{message_id}"
        async with over_http(mcp, headers_of(member)) as client:
            first = json.loads(await read_text(client, uri))
            second = json.loads(await read_text(client, uri))
            index = await read_text(client, INDEX_MD)
    assert first == second
    assert set(first) == {"id", "from", "task_id", "context_id", "text"}
    assert (first["id"], first["from"], first["text"]) == (
        message_id,
        "anonymous",
        "hi",
    )
    assert first["task_id"] == task_id
    record = await (await mcp.resolve(TaskRecords)).get(DEFAULT_TENANT, task_id)
    assert record is not None and record.state == TaskState.SUBMITTED
    assert uri in index


async def test_the_inbox_is_not_found_to_a_non_member(mcp) -> None:
    member = await joined_member(mcp)
    async with mailed(mcp, "hi"):
        [message_id] = await ids_of(mcp, member)
        uris = (INDEX_MD, INDEX_JSON, f"a2a://inbox/{message_id}")
        for headers in (
            {},
            {KEY_HEADER: member.member_key},
            {TOKEN_HEADER: member.member_token},
            headers_of(member, token="wrong"),
            {KEY_HEADER: "mbr_" + "0" * 32, TOKEN_HEADER: member.member_token},
            {KEY_HEADER: "nonsense", TOKEN_HEADER: member.member_token},
            {**headers_of(member), "Hotline-Tenant": "other"},
        ):
            async with over_http(mcp, headers) as client:
                for uri in uris:
                    error = await miss(client, uri)
                    assert (error.code, error.message) == (INVALID_PARAMS, plain(uri))


async def test_a_member_that_left_reads_no_inbox(mcp) -> None:
    from kubed.hotline.hub import Members

    member = await joined_member(mcp)
    async with mailed(mcp, "hi"):
        await (await mcp.resolve(Members)).leave(
            DEFAULT_TENANT, member.member_key, member.member_token
        )
        async with over_http(mcp, headers_of(member)) as client:
            error = await miss(client, INDEX_MD)
    assert error.message == plain(INDEX_MD)


@pytest.mark.parametrize(
    "tail",
    # the last an Arabic-Indic digit one, as the client sends it
    ["_other", "abc", "1-0-0", "1-x", "1" + "0" * 25 + "-0", "%D9%A1-0"],
)
async def test_an_address_naming_no_message_is_the_plain_miss(
    mcp, monkeypatch: pytest.MonkeyPatch, tail: str
) -> None:
    member = await joined_member(mcp)

    async def asked(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a bad id reached the store")

    async with mailed(mcp, "hi"):
        monkeypatch.setattr(Mail, "message", asked)
        uri = f"a2a://inbox/{tail}"
        async with over_http(mcp, headers_of(member)) as client:
            error = await miss(client, uri)
    assert (error.code, error.message) == (INVALID_PARAMS, plain(uri))


async def test_a_well_formed_id_not_in_the_box_is_the_plain_miss(mcp) -> None:
    member = await joined_member(mcp)
    async with mailed(mcp, "hi"):
        uri = "a2a://inbox/9-9"
        async with over_http(mcp, headers_of(member)) as client:
            error = await miss(client, uri)
    assert (error.code, error.message) == (INVALID_PARAMS, plain(uri))


async def test_another_members_message_is_the_plain_miss(mcp) -> None:
    from kubed.hotline.domain import Registration
    from kubed.hotline.hub import Members

    member = await joined_member(mcp)
    other = await (await mcp.resolve(Members)).register(
        DEFAULT_TENANT, Registration(namespace="ops", name="y")
    )
    async with mailed(mcp, "for y", to="ops/y"):
        [theirs] = await ids_of(mcp, other)
        uri = f"a2a://inbox/{theirs}"
        async with over_http(mcp, headers_of(member)) as client:
            error = await miss(client, uri)
            index = await read_text(client, INDEX_MD)
    assert error.message == plain(uri)
    assert theirs not in index


# --- Every path proves the member (MCP-34, Review Focus 2) ---


async def test_a_directory_read_and_a_completion_prove_the_member(mcp) -> None:
    member = await joined_member(mcp)
    read = {"uri": "a2a://inbox"}
    async with mailed(mcp, "hi"):
        [message_id] = await ids_of(mcp, member)
        async with over_http(mcp, headers_of(member)) as client:
            mine = await ext_request(client, "resources/directory/read", **read)
            assert await completed_ids(client) == [message_id]
        for headers in (
            {},
            headers_of(member, token="wrong"),
            {KEY_HEADER: member.member_key},
            {**headers_of(member), "Hotline-Tenant": "other"},
        ):
            async with over_http(mcp, headers) as client:
                with pytest.raises(MCPError) as raised:
                    await ext_request(client, "resources/directory/read", **read)
                assert await completed_ids(client) == []
            error = raised.value.error
            assert (error.code, error.message) == (
                INVALID_PARAMS,
                "Directory not found",
            )
    assert [row["uri"] for row in mine["resources"]] == [f"a2a://inbox/{message_id}"]


async def test_a_member_reads_its_inbox_through_read_resource(mcp) -> None:
    """``on_call_tool`` proves the member and strips its key and token; the nested
    read finds the key bound beside the address."""
    member = await joined_member(mcp)
    async with mailed(mcp, "hi"):
        [message_id] = await ids_of(mcp, member)
        uri = f"a2a://inbox/{message_id}"
        async with over_http(mcp, headers_of(member), url=VSCODE) as client:
            assert "read_resource" in {t.name for t in await client.list_tools()}
            read = await client.call_tool("read_resource", {"uri": uri})
            index = await client.call_tool("read_resource", {"uri": INDEX_MD})
        async with over_http(mcp, url=VSCODE) as stranger:
            with pytest.raises(Exception) as missing:
                await stranger.call_tool("read_resource", {"uri": uri})
    assert json.loads(read.content[0].text)["text"] == "hi"
    assert uri in index.content[0].text
    assert str(missing.value) == plain(uri)


async def test_a_bad_selection_is_refused_in_the_inbox_too(mcp) -> None:
    member = await joined_member(mcp)
    headers = {**headers_of(member), "Hotline-Agents": "a,,="}
    async with mailed(mcp, "hi"), over_http(mcp, headers) as client:
        with pytest.raises(MCPError) as raised:
            await ext_request(client, "resources/directory/read", uri="a2a://inbox")
        index = await miss(client, INDEX_MD)
    error = raised.value.error
    assert error.code == INVALID_PARAMS
    assert error.message.startswith("Directory not found: Hotline-Agents item 2 '='")
    # A resources/read is refused first by HotlineVisibility, as every read is.
    assert index.message.startswith("Hotline-Agents item 2 '='")


async def test_a_selection_hides_no_mail(mcp) -> None:
    member = await joined_member(mcp)
    headers = {**headers_of(member), "Hotline-Agents": "assistant"}
    async with mailed(mcp, "hi"):
        [message_id] = await ids_of(mcp, member)
        async with over_http(mcp, headers) as client:
            index = await read_text(client, INDEX_MD)
    assert f"a2a://inbox/{message_id}" in index


# --- A store that fails (MCP-22) ---


@pytest.mark.parametrize(
    ("failure", "text"),
    [
        (StoreUnavailable(SECRET_URL), "Hotline's store can't be reached; try again."),
        (StoreConflict(SECRET_URL), "Hotline's store is busy; try again."),
    ],
)
async def test_a_store_failure_under_the_folder_is_a_fixed_miss(
    mcp,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: Exception,
    text: str,
) -> None:
    async def fails(*args: Any, **kwargs: Any) -> Any:
        raise failure

    member = await joined_member(mcp)
    async with mailed(mcp, "hi"):
        [message_id] = await ids_of(mcp, member)
        monkeypatch.setattr(Mail, "peek", fails)
        monkeypatch.setattr(Mail, "message", fails)
        caplog.set_level(logging.DEBUG)
        uri = f"a2a://inbox/{message_id}"
        async with over_http(mcp, headers_of(member)) as client:
            folder = await miss(client, INDEX_MD)
            one = await miss(client, uri)
    assert folder.message == f"{plain(INDEX_MD)}: {text}"
    assert one.message == f"{plain(uri)}: {text}"
    logged = "\n".join(r.getMessage() + str(r.exc_info) for r in caplog.records)
    assert type(failure).__name__ in logged
    assert "user:pass" not in caplog.text and "db:6379" not in caplog.text
    assert "user:pass" not in logged and "db:6379" not in logged


# --- The cursor, a2a://inbox/_next (MCP-32) ---

NEXT = "a2a://inbox/_next"


async def read_next(client: Client) -> dict[str, Any]:
    return json.loads(await read_text(client, NEXT))


async def test_next_moves_along_the_box(mcp) -> None:
    member = await joined_member(mcp)
    async with mailed(mcp, "a", "b") as [_, second]:
        ids = await ids_of(mcp, member)
        async with over_http(mcp, headers_of(member)) as client:
            first = await read_next(client)
            then = await read_next(client)
            record = await (await mcp.resolve(TaskRecords)).get(DEFAULT_TENANT, second)
            empty = await read_next(client)
            index = await read_text(client, INDEX_MD)
    assert first["message"]["text"] == "a"
    assert set(first["message"]) == {"id", "from", "task_id", "context_id", "text"}
    assert first["message"]["id"] == ids[0]
    assert (first["uri"], first["remaining"]) == (f"a2a://inbox/{ids[0]}", 1)
    assert first["inbox"] == INDEX_MD
    assert then["message"]["text"] == "b"
    assert (then["uri"], then["remaining"]) == (f"a2a://inbox/{ids[1]}", 0)
    # Its task starts as a take starts it.
    assert record is not None and record.state == TaskState.WORKING
    assert empty == {
        "message": None,
        "uri": None,
        "remaining": 0,
        "inbox": INDEX_MD,
        "next": NEXT,
    }
    assert "a2a://inbox/" + ids[0] not in index and "a2a://inbox/" + ids[1] not in index


async def test_next_names_itself_as_next(mcp) -> None:
    """MCP-32, MCP-36: every ``_next`` answer carries ``next``; read by its headers,
    the cursor's next address is itself."""
    member = await joined_member(mcp)
    async with mailed(mcp, "hi"), over_http(mcp, headers_of(member)) as client:
        given = await read_next(client)
        empty = await read_next(client)
    assert given["message"]["text"] == "hi"
    assert given["next"] == empty["next"] == NEXT


async def test_next_is_never_listed(mcp) -> None:
    member = await joined_member(mcp)
    async with mailed(mcp, "hi"), over_http(mcp, headers_of(member)) as client:
        resources = [str(r.uri) for r in await client.list_resources()]
        found = await client.list_resource_templates()
        templates = [t.uri_template for t in found]
        index = await read_text(client, INDEX_MD)
        rows = await read_text(client, INDEX_JSON)
    assert not any("_next" in uri for uri in (*resources, *templates))
    assert "_next" not in index and "_next" not in rows
    # The message item says how to answer it: by its task_id, naming no address.
    said = " ".join(
        t.description or "" for t in found if "{message_id}" in t.uri_template
    )
    assert "send_message(to=<its from>, task_id=<its task_id>, message=...)" in said
    assert "no task_id" not in said


async def test_next_takes_no_wait(mcp) -> None:
    member = await joined_member(mcp)
    uri = f"{NEXT}?wait=5"
    async with mailed(mcp, "hi"), over_http(mcp, headers_of(member)) as client:
        error = await miss(client, uri)
        given = await read_next(client)
    assert error.message == f"{plain(uri)}: a library address takes no query"
    # Nothing was taken: the next read still gives it.
    assert given["message"]["text"] == "hi"


async def test_next_is_not_found_to_a_non_member(mcp) -> None:
    member = await joined_member(mcp)
    async with mailed(mcp, "hi"):
        for headers in (
            {},
            {KEY_HEADER: member.member_key},
            headers_of(member, token="wrong"),
            {**headers_of(member), "Hotline-Tenant": "other"},
        ):
            async with over_http(mcp, headers) as client:
                error = await miss(client, NEXT)
            assert (error.code, error.message) == (INVALID_PARAMS, plain(NEXT))
        async with over_http(mcp, headers_of(member)) as client:
            given = await read_next(client)
    assert given["message"]["text"] == "hi"  # no miss took it


async def test_a_member_reads_next_through_read_resource(mcp) -> None:
    """Review Focus 1: resources off, the tool call strips the key and token, and
    the nested read takes the key bound beside the address."""
    member = await joined_member(mcp)
    async with mailed(mcp, "hi"):
        async with over_http(mcp, headers_of(member), url=VSCODE) as client:
            read = await client.call_tool("read_resource", {"uri": NEXT})
            after = await client.call_tool("read_resource", {"uri": NEXT})
        async with over_http(mcp, url=VSCODE) as stranger:
            with pytest.raises(Exception) as missing:
                await stranger.call_tool("read_resource", {"uri": NEXT})
    assert json.loads(read.content[0].text)["message"]["text"] == "hi"
    assert json.loads(after.content[0].text)["message"] is None
    assert str(missing.value) == plain(NEXT)


async def test_a_lost_answer_is_acknowledged_by_the_next_read(mcp) -> None:
    """MCP-32: a read cannot tell a retry from the next read, so an answer the
    client lost is acknowledged by whichever read comes after it."""
    member = await joined_member(mcp)
    async with mailed(mcp, "a", "b"):
        [lost, kept] = await ids_of(mcp, member)
        async with over_http(mcp, headers_of(member)) as client:
            await read_next(client)  # answered, and lost on the way
            retried = await read_next(client)
            index = await read_text(client, INDEX_MD)
    assert retried["message"]["id"] == kept
    assert f"a2a://inbox/{lost}" not in index
    assert await ids_of(mcp, member) == [kept]


async def test_a_hook_retakes_what_next_gave_once_idle(
    mcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MCP-32: what ``_next`` gave and nobody acknowledged is a hook's to retake
    (``POST /members/{key}/inbox/take``) once it has been idle ``RETAKE_IDLE``, and
    never before."""
    member = await joined_member(mcp)
    take = f"/members/{member.member_key}/inbox/take"
    auth = {TOKEN_HEADER: member.member_token}
    web = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=mcp.server.http_app()),
        base_url="http://test",
    )
    async with web, mailed(mcp, "hi"):
        async with over_http(mcp, headers_of(member)) as client:
            given = await read_next(client)
        early = await web.post(take, json={}, headers=auth)
        monkeypatch.setattr("kubed.hotline.hub.mail.RETAKE_IDLE", 0)
        late = await web.post(take, json={}, headers=auth)
    assert early.status_code == 204
    assert [m["id"] for m in late.json()["messages"]] == [given["message"]["id"]]


@pytest.mark.parametrize(
    ("failure", "text"),
    [
        (StoreUnavailable(SECRET_URL), "Hotline's store can't be reached; try again."),
        (StoreConflict(SECRET_URL), "Hotline's store is busy; try again."),
    ],
)
async def test_a_store_failure_under_next_is_a_fixed_miss(
    mcp,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: Exception,
    text: str,
) -> None:
    """Review Focus 5: the failure's text never leaves, and nothing is taken."""

    async def fails(*args: Any, **kwargs: Any) -> Any:
        raise failure

    member = await joined_member(mcp)
    async with mailed(mcp, "hi"):
        caplog.set_level(logging.DEBUG)
        async with over_http(mcp, headers_of(member)) as client:
            with monkeypatch.context() as patched:
                patched.setattr(Inbox, "pending", fails)
                error = await miss(client, NEXT)
            given = await read_next(client)
    assert error.message == f"{plain(NEXT)}: {text}"
    logged = "\n".join(r.getMessage() + str(r.exc_info) for r in caplog.records)
    assert type(failure).__name__ in logged
    assert "user:pass" not in caplog.text and "db:6379" not in caplog.text
    assert "user:pass" not in logged and "db:6379" not in logged
    assert given["message"]["text"] == "hi"


def failing_once(real: Any, failure: Exception) -> Any:
    """``real``, raising ``failure`` on its first call only."""
    calls: list[int] = []

    async def once(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise failure
        return await real(*args, **kwargs)

    return once


@pytest.mark.parametrize(
    "failure", [StoreConflict(SECRET_URL), StoreUnavailable(SECRET_URL)]
)
async def test_a_task_that_fails_to_start_still_delivers_its_message(
    app,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: Exception,
) -> None:
    """Nothing after the take fails a ``_next`` read: the server knows it sent no
    answer, so a miss there would leave the message for the retry to acknowledge.
    The task record's compare-and-set failing is logged as one warning naming its
    type, and the read gives the message all the same. On both engines."""
    member = await joined_member(app)
    async with mailed(app, "a", "b") as [first_task, _]:
        ids = await ids_of(app, member)
        monkeypatch.setattr(Mail, "_start", failing_once(Mail._start, failure))
        caplog.set_level(logging.DEBUG)
        async with over_http(app, headers_of(member)) as client:
            caplog.clear()
            first = await read_next(client)
            warned = [r for r in caplog.records if r.levelno >= logging.WARNING]
            then = await read_next(client)
            empty = await read_next(client)
        left = await ids_of(app, member)
    assert first["message"]["id"] == ids[0] and first["message"]["text"] == "a"
    assert (first["uri"], first["remaining"]) == (f"a2a://inbox/{ids[0]}", 1)
    assert then["message"]["id"] == ids[1] and then["remaining"] == 0
    assert empty["message"] is None and left == []
    [line] = warned
    assert line.levelno == logging.WARNING and line.exc_info is None
    said = line.getMessage()
    assert type(failure).__name__ in said
    for private in (member.member_key, first_task, ids[0], "user:pass", "db:6379"):
        assert private not in said


async def test_a_size_that_fails_before_the_take_loses_nothing(
    app, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The box's size is read before the take, so a store failure there is the fixed
    miss with nothing taken: the retry gives the same message. On both engines."""
    member = await joined_member(app)
    async with mailed(app, "a", "b"):
        ids = await ids_of(app, member)
        async with over_http(app, headers_of(member)) as client:
            monkeypatch.setattr(
                Inbox, "size", failing_once(Inbox.size, StoreConflict(SECRET_URL))
            )
            error = await miss(client, NEXT)
            retried = await read_next(client)
            then = await read_next(client)
            empty = await read_next(client)
        left = await ids_of(app, member)
    assert error.message == f"{plain(NEXT)}: Hotline's store is busy; try again."
    assert retried["message"]["id"] == ids[0] and retried["remaining"] == 1
    assert then["message"]["id"] == ids[1] and then["remaining"] == 0
    assert empty["message"] is None and left == []


async def test_the_key_and_token_in_the_query_are_the_plain_miss(mcp) -> None:
    """Only headers carry a member's key and token: a URL ends up in logs."""
    member = await joined_member(mcp)
    key, token = member.member_key, member.member_token
    queries = (
        f"member_key={key}&member_token={token}",
        f"Hotline-Member-Key={key}&Hotline-Member-Token={token}",
    )
    async with mailed(mcp, "hi"):
        for query in queries:
            async with over_http(mcp, url=f"http://test/mcp?{query}") as client:
                error = await miss(client, NEXT)
            assert (error.code, error.message) == (INVALID_PARAMS, plain(NEXT))
        async with over_http(mcp, headers_of(member)) as client:
            given = await read_next(client)
    assert given["message"]["text"] == "hi"  # no query took it


# --- A wrong token: a tool call refuses, a read misses (MCP-2, MCP-34) ---

TOKEN_REFUSED = "the member token is missing, wrong or superseded"


async def test_a_wrong_token_is_refused_by_a_tool_call_and_missed_by_a_read(
    mcp,
) -> None:
    """The ``read_resource`` tool is a tool call: a wrong token is refused with its
    text before the nested read runs, as on every call (MCP-2). Only a direct
    ``resources/read`` is the inbox's plain miss (MCP-34)."""
    member = await joined_member(mcp)
    proofs = (
        (headers_of(member, token="wrong"), TOKEN_REFUSED),
        ({**headers_of(member), "Hotline-Tenant": "other"}, "no such member"),
    )
    async with mailed(mcp, "hi"):
        [message_id] = await ids_of(mcp, member)
        uris = (NEXT, INDEX_MD, f"a2a://inbox/{message_id}")
        for headers, text in proofs:
            refused: dict[str, str] = {}
            async with over_http(mcp, headers, url=VSCODE) as client:
                for uri in uris:
                    with pytest.raises(ToolError) as raised:
                        await client.call_tool("read_resource", {"uri": uri})
                    refused[uri] = str(raised.value)
            async with over_http(mcp, headers) as client:
                missed = {uri: (await miss(client, uri)).message for uri in uris}
            assert refused == dict.fromkeys(uris, text)
            assert missed == {uri: plain(uri) for uri in uris}
        async with over_http(mcp, headers_of(member)) as client:
            given = await read_next(client)
    assert given["message"]["text"] == "hi"  # no path took it


# --- A box entry Hotline didn't write (MCP-19, MCP-32) ---


async def test_an_entry_that_is_no_message_is_the_plain_miss(
    mcp, caplog: pytest.LogCaptureFixture
) -> None:
    """An entry with no string ``task_id`` is not found, logged once naming only its
    id; ``_next`` misses it once, and its next read moves on."""
    member = await joined_member(mcp)
    inbox = await mcp.resolve(Inbox)
    box = box_name(DEFAULT_TENANT, member.member_key)
    odd = await inbox.send(box, {"from": "ops/odd", "text": "odd words"})
    async with mailed(mcp, "hi"):
        uri = f"a2a://inbox/{odd}"
        caplog.set_level(logging.DEBUG)
        async with over_http(mcp, headers_of(member)) as client:
            caplog.clear()
            one = await miss(client, uri)
            logged = [r for r in caplog.records if r.levelno >= logging.WARNING]
            caplog.clear()
            first = await miss(client, NEXT)
            by_next = [r for r in caplog.records if r.levelno >= logging.WARNING]
            then = await read_next(client)
    assert (one.code, one.message) == (INVALID_PARAMS, plain(uri))
    assert first.message == plain(NEXT)
    for warned in (logged, by_next):
        [line] = warned
        assert line.levelno == logging.WARNING and odd in line.getMessage()
        assert line.exc_info is None
    for record in caplog.records:
        text = record.getMessage() + str(record.exc_info)
        assert "odd words" not in text and "ops/odd" not in text
    assert then["message"]["text"] == "hi"


async def test_an_entry_that_is_no_message_is_not_a_row(
    mcp, caplog: pytest.LogCaptureFixture
) -> None:
    """The folder parses each entry as a read does: one Hotline didn't write is no
    row (and no completion), logged once naming only its id, as its read misses."""
    member = await joined_member(mcp)
    inbox = await mcp.resolve(Inbox)
    box = box_name(DEFAULT_TENANT, member.member_key)
    odd = await inbox.send(box, {"from": 5, "task_id": None, "text": "odd words"})
    async with mailed(mcp, "hi") as [task_id]:
        [_, message_id] = await ids_of(mcp, member)
        caplog.set_level(logging.DEBUG)
        async with over_http(mcp, headers_of(member)) as client:
            caplog.clear()
            rows = json.loads(await read_text(client, INDEX_JSON))
            warned = [r for r in caplog.records if r.levelno >= logging.WARNING]
            index = await read_text(client, INDEX_MD)
            completed = await completed_ids(client)
    assert [row["uri"] for row in rows] == [f"a2a://inbox/{message_id}"]
    assert rows[0]["_meta"]["io.kubed.hotline/task_id"] == task_id
    assert odd not in index and "None" not in index and odd not in completed
    [line] = warned
    assert line.levelno == logging.WARNING and odd in line.getMessage()
    assert line.exc_info is None
    for record in caplog.records:
        assert "odd words" not in record.getMessage() + str(record.exc_info)
