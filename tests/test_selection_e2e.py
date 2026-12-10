"""The selection through MCP, end to end (MCP-23 to MCP-27): the agents mode's tools,
``a2a://agents``, the ghost text, the ``a2a://`` cards and the refusals, over in-process HTTP
with the real lifespan and Docket worker. The module takes ``engine``, so it runs on
the memory engine and, with a Redis at hand, on Redis too."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import ToolError
from kubed.mcp.protocol import INVALID_PARAMS, MCPError
from kubed.mcp.queue import Inbox

from kubed.hotline.domain import DEFAULT_TENANT, Registration, TaskState
from kubed.hotline.domain.selection import SHAPE
from kubed.hotline.hub import Hub, Members
from kubed.hotline.hub.member_records import box_name
from tests.fakes import agent_tools
from tests.test_agent_tools import over_http
from tests.test_visibility import KEY_HEADER, TOKEN_HEADER

pytestmark = pytest.mark.unit

ENDS = 5.0
AGENTS = "Hotline-Agents"
MODE = "Hotline-Tools"


@pytest.fixture
def app(state):
    return state()


async def join(app, namespace: str, name: str, **labels: str) -> Any:
    members = await app.resolve(Members)
    return await members.register(
        DEFAULT_TENANT,
        Registration(namespace=namespace, name=name, labels=labels),
    )


def creds(joined: Any, **more: str) -> dict[str, str]:
    return {KEY_HEADER: joined.member_key, TOKEN_HEADER: joined.member_token, **more}


async def mail_of(app, joined: Any) -> list[dict[str, Any]]:
    inbox = await app.resolve(Inbox)
    taken = await inbox.take(
        box_name(DEFAULT_TENANT, joined.member_key), reader="the-test", count=10
    )
    return [message for _, message in taken]


async def refusal(client, tool: str, arguments: dict[str, Any]) -> str:
    with pytest.raises(ToolError) as refused:
        await client.call_tool(tool, arguments)
    return str(refused.value)


async def test_the_agents_mode_lists_a_tool_per_selected_member(app) -> None:
    await join(app, "ops", "x")
    await join(app, "cluster", "cluster-15")
    await join(app, "ops", "p", team="party")
    await join(app, "cluster", "cluster-16")
    headers = {MODE: "agents", AGENTS: "*/cluster-*,label:team=party"}
    async with over_http(app, headers, mode="legacy") as client:
        names = [tool.name for tool in agent_tools(await client.list_tools())]
    # Newest first; the configured agents are not selected. A client without tasks
    # is listed cancel_task too (MCP-4).
    assert names == ["cluster-16", "p", "cluster-15", "cancel_task"]


async def test_the_agents_mode_lists_members_only_under_a_selection(app) -> None:
    await join(app, "cluster", "cluster-15")
    async with over_http(app, {MODE: "agents"}, mode="legacy") as client:
        none = [tool.name for tool in agent_tools(await client.list_tools())]
    async with over_http(app, {MODE: "agents", AGENTS: "*/*"}, mode="legacy") as client:
        every = [tool.name for tool in agent_tools(await client.list_tools())]
    # R1: no selection keeps the configured agents; any item, even */*, reaches members.
    assert none == ["assistant", "reviewer", "cancel_task"]
    assert every == ["assistant", "reviewer", "cluster-15", "cancel_task"]


async def test_a2a_agents_is_the_selection(app) -> None:
    await join(app, "ops", "x")
    await join(app, "ops", "p", team="party")
    url = "http://test/mcp?agents=assistant&agents=label:team=party"
    async with over_http(app, url=url, mode="legacy") as client:
        result = await client.read_resource("a2a://agents/_index.json")
    names = [row["name"] for row in json.loads(result[0].text)]
    assert sorted(names) == ["assistant", "ops/p"]


async def test_a_member_tool_sends_mail(app) -> None:
    target = await join(app, "cluster", "cluster-15")
    sender = await join(app, "ops", "x")
    headers = creds(sender, **{MODE: "agents", AGENTS: "*/cluster-*"})
    async with over_http(app, headers, mode="legacy") as client:
        sent = await client.call_tool(
            "cluster-15", {"message": "hi", "wait_seconds": 0}
        )
    assert sent.structured_content["agent"] == "cluster/cluster-15"
    [message] = await mail_of(app, target)
    assert message["from"] == "ops/x"
    assert "hi" in str(message)


async def test_a_send_outside_the_selection_is_a_ghost(app) -> None:
    await join(app, "ops", "x")
    await join(app, "cluster", "cluster-15")
    async with over_http(app, {AGENTS: "*/cluster-*"}, mode="legacy") as client:
        texts = [
            (
                await refusal(client, "send_message", {"to": to, "message": "hi"})
            ).replace(to, "<to>")
            for to in ("ops/x", "ops/ghost")
        ]
    assert texts[0] == texts[1]
    assert "cluster/cluster-15" in texts[0]
    headers = {MODE: "agents", AGENTS: "*/cluster-*"}
    async with over_http(app, headers, mode="legacy") as client:
        tools = [
            (await refusal(client, name, {"message": "hi"})).replace(
                f"'{name}'", "'<tool>'"
            )
            for name in ("x", "ghost")
        ]
    assert tools[0] == tools[1]
    assert "cluster/cluster-15" in tools[0]


async def test_a_card_outside_the_selection_is_the_plain_miss(app) -> None:
    await join(app, "ops", "x")
    await join(app, "cluster", "cluster-15")
    async with over_http(app, {AGENTS: "*/cluster-*"}, mode="legacy") as client:
        texts = []
        for name in ("x", "ghost"):
            uri = f"a2a://agents/ops/{name}"
            with pytest.raises(MCPError) as unknown:
                await client.read_resource(uri)
            assert unknown.value.error.message == f"Resource not found: '{uri}'"
            texts.append(str(unknown.value).replace(name, "<name>"))
        card = await client.read_resource("a2a://agents/cluster/cluster-15")
    assert texts[0] == texts[1]
    assert "cluster-15" in card[0].text


@pytest.mark.parametrize("mode", ["directory", "agents"])
async def test_a_bad_item_is_invalid_params_on_every_request(app, mode: str) -> None:
    headers = {MODE: mode, AGENTS: "label:k=%zz"}
    text = f"Hotline-Agents item 1 'label:k=%zz' {SHAPE}"
    async with over_http(app, headers, mode="legacy") as client:
        with pytest.raises(MCPError) as listing:
            await client.list_tools()
        with pytest.raises(MCPError) as called:
            await client.call_tool("send_message", {"to": "a", "message": "hi"})
        with pytest.raises(MCPError) as read:
            await client.read_resource("a2a://tasks/tsk_1")
    for refused in (listing, called, read):
        assert (refused.value.error.code, refused.value.error.message) == (
            INVALID_PARAMS,
            text,
        )


async def test_path_a_keeps_a_repeated_selection(app) -> None:
    """The worker reads the selection from the carry: with only the first repeat
    carried, ``cluster-15`` would be an unknown agent there."""
    target = await join(app, "cluster", "cluster-15")
    url = "http://test/mcp?agents=assistant&agents=*/cluster-*"
    async with over_http(app, {MODE: "agents"}, url=url) as client:
        task = await call_tool_task(
            client, "cluster-15", {"message": "hi", "wait_seconds": 0}
        )
        result = await asyncio.wait_for(task.result(), ENDS)
    assert result.structured_content["agent"] == "cluster/cluster-15"
    [message] = await mail_of(app, target)
    assert "hi" in str(message)


async def test_an_answer_outside_the_selection_lands(app) -> None:
    bob = await join(app, "ops", "bob")
    cluster = await join(app, "cluster", "cluster-15")
    async with over_http(app, creds(bob), mode="legacy") as client:
        sent = await client.call_tool(
            "send_message",
            {"to": "cluster/cluster-15", "message": "hi", "wait_seconds": 0},
        )
    task_id = sent.structured_content["task_id"]
    [message] = await mail_of(app, cluster)
    # The answerer selects only the configured agent: bob is outside it.
    async with over_http(
        app, creds(cluster, **{AGENTS: "assistant"}), mode="legacy"
    ) as c:
        await c.call_tool(
            "send_message",
            {"to": message["from"], "message": "back", "wait_seconds": 0},
        )
    task = await (await app.resolve(Hub)).get(DEFAULT_TENANT, "ops/bob", task_id)
    assert task.state == TaskState.COMPLETED


async def test_a_selection_follows_a_new_name(app) -> None:
    old = await join(app, "cluster", "cluster-15")
    headers = {MODE: "agents", AGENTS: "cluster/cluster-*"}
    async with over_http(app, headers, mode="legacy") as client:
        before = [tool.name for tool in agent_tools(await client.list_tools())]
        members = await app.resolve(Members)
        await members.leave(DEFAULT_TENANT, old.member_key, old.member_token)
        await join(app, "cluster", "cluster-16")
        after = [tool.name for tool in agent_tools(await client.list_tools())]
    assert before == ["cluster-15", "cancel_task"]
    # The left member's record lives, so it stays selected (MCP-23).
    assert after == ["cluster-16", "cluster-15", "cancel_task"]


async def test_a_member_joining_leaves_an_exact_tool_as_it_is(app) -> None:
    headers = {MODE: "agents", AGENTS: "reviewer, ops/*"}
    async with over_http(app, headers, mode="legacy") as client:
        before = [tool.name for tool in agent_tools(await client.list_tools())]
        await join(app, "ops", "reviewer")
        after = [tool.name for tool in agent_tools(await client.list_tools())]
        # The exact item still names the configured agent (offline here), never
        # MCP-24's stale tool.
        text = await refusal(client, "reviewer", {"message": "hi"})
    assert before == ["reviewer", "cancel_task"]
    assert after == ["reviewer", "ops__reviewer", "cancel_task"]
    assert text == "Agent 'reviewer' is currently offline."


async def test_a_label_value_outside_latin_1_works_on_both_paths(app) -> None:
    target = await join(app, "ops", "euro", team="\u20ac")
    await join(app, "ops", "other", team="x")
    url = "http://test/mcp?agents=label:team=%E2%82%AC"
    async with over_http(app, {MODE: "agents"}, url=url, mode="legacy") as client:
        names = [tool.name for tool in agent_tools(await client.list_tools())]
        listed = await client.read_resource("a2a://agents/_index.json")
        sent = await client.call_tool("euro", {"message": "hi", "wait_seconds": 0})
    assert names == ["euro", "cancel_task"]
    assert [row["name"] for row in json.loads(listed[0].text)] == ["ops/euro"]
    assert sent.structured_content["agent"] == "ops/euro"
    # Path A: the worker rebuilds the selection from the carry.
    async with over_http(app, {MODE: "agents"}, url=url) as client:
        task = await call_tool_task(
            client, "euro", {"message": "yo", "wait_seconds": 0}
        )
        result = await asyncio.wait_for(task.result(), ENDS)
    assert result.structured_content["agent"] == "ops/euro"
    assert len(await mail_of(app, target)) == 2
