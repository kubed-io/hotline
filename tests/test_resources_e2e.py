"""Resources first, end to end, behind a gateway prefix (MCP-19, MCP-20, MCP-32 to
MCP-34): the real composition, its lifespan and Docket worker. A caller and a member
use nothing but ``send_message`` and the ``a2a://`` resources, and each follows only
the addresses it was handed, behind ``hl+``, on both paths. Nothing inside Hotline is
faked, and the member joins through ``POST /members/register``. Takes ``engine``."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastmcp import Client
from fastmcp_tasks.client import call_tool_task
from kubed.mcp.protocol import MCPError

from kubed.hotline.main import create_app
from kubed.hotline.mcp.hints import INBOX_HINT, NEXT
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, config, serving
from tests.test_hints import links_of
from tests.test_mail_e2e import join
from tests.test_prefix import PLAIN, blocks_of

pytestmark = pytest.mark.unit

PREFIX = "hl+"
GATEWAY = {"X-MCP-Resource-Prefix": PREFIX}
OFF = {"Hotline-Tasks": "off"}
AGENT, KEY, TOKEN = "Hotline-Agent", "Hotline-Member-Key", "Hotline-Member-Token"
DIRECTORY = f"{PREFIX}a2a://agents/_index.md"
DIRECTORY_ROWS = f"{PREFIX}a2a://agents/_index.json"
INBOX = f"{PREFIX}a2a://inbox/_index.md"
INBOX_ROWS = f"{PREFIX}a2a://inbox/_index.json"
CURSOR = f"{PREFIX}{NEXT}"


def build(engine: dict[str, Any]):
    return create_app({**config(engine), "members": {"answer_timeout": 30}})


class Seen:
    """Every text an actor was handed: the instructions, the tool descriptions, each
    read, and each result's text blocks, link uris and structured content."""

    def __init__(self) -> None:
        self.said: list[str] = []

    async def read(self, client: Client, uri: str) -> str:
        [first, *_] = await client.read_resource(uri)
        self.said.append(first.text)
        return first.text

    async def json(self, client: Client, uri: str) -> Any:
        return json.loads(await self.read(client, uri))

    async def send(self, client: Client, path: str, arguments: dict[str, Any]) -> Any:
        if path == "A":
            task = await call_tool_task(client, "send_message", arguments)
            result = await asyncio.wait_for(task.result(), ENDS)
        else:
            result = await client.call_tool("send_message", arguments)
        self.said += blocks_of(result)
        return result

    async def tools(self, client: Client) -> list[str]:
        listed = await client.list_tools()
        self.said += [t.description or "" for t in listed]
        return [t.name for t in listed]

    def told(self, client: Client) -> str:
        said = client.instructions or ""
        self.said.append(said)
        return said


@pytest.mark.parametrize("path", ["A", "B"])
async def test_a_caller_and_a_member_need_only_send_message_and_resources(
    engine, path: str
) -> None:
    app = build(engine)
    seen = Seen()
    gateway = {**GATEWAY, **(OFF if path == "B" else {})}
    # With tasks off, cancel_task stands in for tasks/cancel (MCP-4).
    tools = ["send_message", "join", "leave"]
    if path == "B":
        tools = ["send_message", "cancel_task", "join", "leave"]
    async with serving(app, OpenAIMock()) as served, asyncio.timeout(ENDS):
        joined = await join(served, "ops", "helper")
        # The caller finds the member in the directory its instructions name, reads
        # its card, and mails it.
        async with served.mcp({**gateway, AGENT: "dev/alice"}) as alice:
            assert DIRECTORY in seen.told(alice)
            # ``join`` and ``leave`` are a client plugin's, which hides them.
            assert await seen.tools(alice) == tools
            directory = await seen.read(alice, DIRECTORY)
            [row] = [
                r
                for r in await seen.json(alice, DIRECTORY_ROWS)
                if r["name"] == "ops/helper"
            ]
            assert row["uri"] == f"{PREFIX}a2a://agents/ops/helper"
            assert row["uri"] in directory
            assert (await seen.json(alice, row["uri"]))["name"] == "helper"
            asked = await seen.send(
                alice, path, {"to": "ops/helper", "message": "ping", "wait_seconds": 0}
            )
        task_id = asked.structured_content["task_id"]
        assert asked.structured_content["state"] == "submitted"
        [link] = links_of(asked)
        assert str(link.uri) == f"{PREFIX}a2a://tasks/{task_id}"
        # Two more senders: one sender's second send would supersede its first
        # (MAIL-5).
        for sender, text in (("dev/bob", "two"), ("dev/carol", "three")):
            async with served.mcp({**gateway, AGENT: sender}) as other:
                await seen.send(
                    other,
                    path,
                    {"to": "ops/helper", "message": text, "wait_seconds": 0},
                )

        member = {**gateway, KEY: joined["member_key"], TOKEN: joined["member_token"]}
        async with served.mcp(member) as helper:
            assert CURSOR in seen.told(helper)
            assert await seen.tools(helper) == tools
            rows = await seen.json(helper, INBOX_ROWS)
            assert [r["name"] for r in rows] == ["dev/alice", "dev/bob", "dev/carol"]
            box = [r["uri"] for r in rows]
            # The first _next answer is lost on the way: the test keeps it only to
            # compare.
            lost = await seen.json(helper, CURSOR)
            assert lost["message"]["text"] == "ping"
            assert lost["message"]["from"] == "dev/alice"
            assert (lost["uri"], lost["remaining"], lost["inbox"]) == (box[0], 2, INBOX)
            # It comes back: still a row, and its row's address reads it unchanged.
            again = await seen.json(helper, INBOX_ROWS)
            assert [r["uri"] for r in again] == box
            assert await seen.json(helper, again[0]["uri"]) == lost["message"]
            inbox = await seen.read(helper, INBOX)
            assert all(uri in inbox for uri in box)
            # The take started the caller's task.
            async with served.mcp({**gateway, AGENT: "dev/alice"}) as alice:
                assert (await seen.json(alice, str(link.uri)))["state"] == "working"
            # The next _next read gives the next message and acks the lost one for
            # good.
            second = await seen.json(helper, CURSOR)
            assert (second["message"]["text"], second["uri"], second["remaining"]) == (
                "two",
                box[1],
                1,
            )
            with pytest.raises(MCPError) as missed:
                await helper.read_resource(box[0])
            assert missed.value.code == -32602
            assert box[0] in missed.value.message
            assert [r["uri"] for r in await seen.json(helper, INBOX_ROWS)] == box[1:]
            # The member answers the caller; one message still waits, and the link
            # says so.
            answered = await seen.send(
                helper, path, {"to": "dev/alice", "message": "pong"}
            )
            out = answered.structured_content
            assert (out["task_id"], out["state"], out["message"]) == (
                task_id,
                "completed",
                "pong",
            )
            [more] = links_of(answered)
            assert str(more.uri) == CURSOR
            assert (
                answered.content[-1].text == f"{CURSOR}: {INBOX_HINT.format(count=1)}"
            )
            third = await seen.json(helper, str(more.uri))
            assert (third["message"]["text"], third["uri"], third["remaining"]) == (
                "three",
                box[2],
                0,
            )
            # Read until null: the box is walked once and is empty.
            last = await seen.json(helper, CURSOR)
            assert last == {
                "message": None,
                "uri": None,
                "remaining": 0,
                "inbox": INBOX,
                "next": CURSOR,  # read by headers, the cursor's next is itself
            }
            assert await seen.json(helper, INBOX_ROWS) == []

        # The caller follows its link.
        async with served.mcp({**gateway, AGENT: "dev/alice"}) as alice:
            done = await seen.json(alice, f"{link.uri}?wait=10")
    assert (done["state"], done["message"]) == ("completed", "pong")
    # Every address either actor was handed is written once.
    assert sum(text.count(f"{PREFIX}a2a://") for text in seen.said) > len(box)
    for text in seen.said:
        assert PLAIN.search(text) is None, text
        assert f"{PREFIX}{PREFIX}" not in text, text
