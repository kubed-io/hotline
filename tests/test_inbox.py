"""The inbox as resources (MCP-19, MCP-32, MCP-34, MBR-7): ``a2a://inbox``, the
member's mail as a folder, and ``a2a://inbox/{message_id}``, one message. Read over
in-process HTTP with the member's headers, because the member is the point."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastmcp import Client
from kubed.mcp import QuickMCP
from kubed.mcp.protocol import INVALID_PARAMS, MCPError
from kubed.mcp.store import StoreConflict, StoreUnavailable

from kubed.hotline.domain import DEFAULT_TENANT, TaskState
from kubed.hotline.hub import Mail, TaskRecords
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
