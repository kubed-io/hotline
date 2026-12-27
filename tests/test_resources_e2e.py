"""Resources first, end to end, behind a gateway prefix (MCP-19, MCP-20, MCP-39): the
real composition, its lifespan and Docket worker. Two names use nothing but
``send_message`` and the ``a2a://`` resources, and each follows only the addresses it
was handed, behind ``hl+``, on both paths. Nothing inside Hotline is faked. Takes
``engine``."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastmcp import Client
from fastmcp_tasks.client import call_tool_task
from kubed.mcp.protocol import MCPError

from kubed.hotline.main import create_app
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, config, serving
from tests.test_hints import links_of
from tests.test_prefix import PLAIN, blocks_of

pytestmark = pytest.mark.unit

PREFIX = "hl+"
GATEWAY = {"X-MCP-Resource-Prefix": PREFIX}
OFF = {"Hotline-Tasks": "off"}
AGENT = "Hotline-Agent"
DIRECTORY = f"{PREFIX}a2a://agents/_index.md"
DIRECTORY_ROWS = f"{PREFIX}a2a://agents/_index.json"
INBOX = f"{PREFIX}a2a://inbox/_index.md"
INBOX_ROWS = f"{PREFIX}a2a://inbox/_index.json"
NEXT = f"{PREFIX}a2a://inbox/next"


def build(engine: dict[str, Any]):
    return create_app({**config(engine), "mail": {"answer_timeout": 30}})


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


async def mail_rows(seen: Seen, client: Client) -> list[dict[str, Any]]:
    """The inbox folder's rows but ``next``'s."""
    return [r for r in await seen.json(client, INBOX_ROWS) if r["uri"] != NEXT]


async def mailed(served: Any, seen: Seen, headers: dict[str, str], text: str) -> Any:
    """``text`` mailed to ``ops/helper`` by a client without tasks, on either path:
    a send as an MCP task holds until its mail is answered (MCP-12)."""
    async with served.mcp(headers, mode="legacy") as client:
        return await seen.send(
            client, "B", {"to": "ops/helper", "message": text, "wait_seconds": 0}
        )


@pytest.mark.parametrize("path", ["A", "B"])
async def test_two_names_need_only_send_message_and_resources(
    engine, path: str
) -> None:
    app = build(engine)
    seen = Seen()
    gateway = {**GATEWAY, **(OFF if path == "B" else {})}
    # With tasks off, cancel_task stands in for tasks/cancel (MCP-4).
    tools = ["send_message"]
    if path == "B":
        tools = ["send_message", "cancel_task"]
    helper_headers = {**gateway, AGENT: "ops/helper"}
    async with serving(app, OpenAIMock()) as served, asyncio.timeout(ENDS):
        # The helper's first request makes its inbox (MAIL-23).
        async with served.mcp(helper_headers) as helper:
            assert DIRECTORY in seen.told(helper)
            assert await mail_rows(seen, helper) == []
        # The caller finds the helper in the directory its instructions name, reads
        # its card, and mails it.
        async with served.mcp({**gateway, AGENT: "dev/alice"}) as alice:
            assert DIRECTORY in seen.told(alice)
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
            asked = await mailed(served, seen, {**gateway, AGENT: "dev/alice"}, "ping")
        task_id = asked.structured_content["task_id"]
        assert asked.structured_content["state"] == "submitted"
        [link] = links_of(asked)
        assert str(link.uri) == f"{PREFIX}a2a://tasks/{task_id}"
        # Two more messages, from two more senders (MAIL-23).
        for sender, text in (("dev/bob", "two"), ("dev/carol", "three")):
            await mailed(served, seen, {**gateway, AGENT: sender}, text)

        async with served.mcp(helper_headers) as helper:
            rows = await mail_rows(seen, helper)
            assert [r["name"] for r in rows] == ["dev/alice", "dev/bob", "dev/carol"]
            box = [r["uri"] for r in rows]
            first = await seen.json(helper, NEXT)
            assert (first["message"]["text"], first["message"]["from"]) == (
                "ping",
                "dev/alice",
            )
            assert (first["uri"], first["waiting"]) == (box[0], 2)
            # Taken, it is still a row, and its row's address reads it unchanged.
            assert [r["uri"] for r in await mail_rows(seen, helper)] == box
            assert await seen.json(helper, box[0]) == first["message"]
            inbox = await seen.read(helper, INBOX)
            assert all(uri in inbox for uri in box)
            # The take started the caller's task.
            async with served.mcp({**gateway, AGENT: "dev/alice"}) as alice:
                assert (await seen.json(alice, str(link.uri)))["state"] == "working"
            # The helper answers the caller by its task (MAIL-33).
            answered = await seen.send(
                helper,
                path,
                {"to": "dev/alice", "task_id": task_id, "message": "pong"},
            )
            out = answered.structured_content
            assert (out["task_id"], out["state"], out["message"]) == (
                task_id,
                "completed",
                "pong",
            )
            assert links_of(answered) == []
            # Answered, it is no longer in the inbox.
            with pytest.raises(MCPError) as missed:
                await helper.read_resource(box[0])
            assert missed.value.code == -32602
            assert box[0] in missed.value.message
            second = await seen.json(helper, NEXT)
            third = await seen.json(helper, NEXT)
            assert [
                (m["message"]["text"], m["uri"], m["waiting"])
                for m in (
                    second,
                    third,
                )
            ] == [("two", box[1], 1), ("three", box[2], 0)]
            # Read until null: nothing waits, and the taken two stay listed.
            last = await seen.json(helper, NEXT)
            assert last == {"message": None, "uri": None, "waiting": 0}
            assert [r["uri"] for r in await mail_rows(seen, helper)] == box[1:]

        # The caller follows its link.
        async with served.mcp({**gateway, AGENT: "dev/alice"}) as alice:
            done = await seen.json(alice, f"{link.uri}?wait=10")
    assert (done["state"], done["message"]) == ("completed", "pong")
    # Every address either actor was handed is written once.
    assert sum(text.count(f"{PREFIX}a2a://") for text in seen.said) > len(box)
    for text in seen.said:
        assert PLAIN.search(text) is None, text
        assert f"{PREFIX}{PREFIX}" not in text, text
