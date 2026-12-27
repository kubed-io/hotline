"""The selection through MCP, end to end (MCP-23 to MCP-27): the agents mode's tools,
``a2a://agents``, the ghost text, the ``a2a://`` cards and the refusals, over in-process HTTP
with the real lifespan and Docket worker. The module takes ``engine``, so it runs on
the memory engine and, with a Redis at hand, on Redis too."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import ToolError
from kubed.mcp.protocol import INVALID_PARAMS, MCPError
from kubed.mcp.queue import Inbox

from kubed.hotline.domain import DEFAULT_TENANT, TaskState
from kubed.hotline.domain.selection import SHAPE
from kubed.hotline.hub import Hub, Inboxes
from kubed.hotline.hub.records import box_name
from kubed.hotline.main import create_app
from tests.conftest import AGENTS as CONFIGURED
from tests.conftest import BACKENDS
from tests.fakes import CALLER, until
from tests.test_agent_tools import over_http

pytestmark = pytest.mark.unit

ENDS = 5.0
AGENT = "Hotline-Agent"
AGENTS = "Hotline-Agents"
MODE = "Hotline-Tools"


@pytest.fixture
def app(state):
    return state()


async def opened(app, namespace: str, name: str, client: str = "other") -> str:
    """The name's inbox, as a test client of that name with no sign-in makes it
    (AUTH-3); its address."""
    address = f"{namespace}/{name}"
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, f"{address}@.{client}")
    return address


async def mail_of(app, address: str, client: str = "other") -> list[dict[str, Any]]:
    inbox = await app.resolve(Inbox)
    taken = await inbox.take(
        box_name(DEFAULT_TENANT, f"{address}@.{client}"), reader="the-test", count=10
    )
    return [message for _, message in taken]


async def refusal(client, tool: str, arguments: dict[str, Any]) -> str:
    with pytest.raises(ToolError) as refused:
        await client.call_tool(tool, arguments)
    return str(refused.value)


async def test_the_agents_mode_lists_a_tool_per_selected_inbox(app) -> None:
    await opened(app, "ops", "x")
    await opened(app, "cluster", "cluster-15")
    await opened(app, "ops", "p")
    await opened(app, "cluster", "cluster-16")
    headers = {MODE: "agents", AGENTS: "*/cluster-*,ops/p"}
    async with over_http(app, headers, mode="legacy") as client:
        names = [tool.name for tool in await client.list_tools()]
    # Newest first; the configured agents are not selected. A client without tasks
    # is listed cancel_task too (MCP-4).
    assert names == ["cluster-16", "p", "cluster-15", "cancel_task"]


async def test_the_agents_mode_lists_inboxes_only_under_a_selection(app) -> None:
    await opened(app, "cluster", "cluster-15")
    async with over_http(app, {MODE: "agents"}, mode="legacy") as client:
        none = [tool.name for tool in await client.list_tools()]
    async with over_http(app, {MODE: "agents", AGENTS: "*/*"}, mode="legacy") as client:
        every = [tool.name for tool in await client.list_tools()]
    # R1: no selection keeps the configured agents; any item, even */*, reaches
    # inboxes, the caller's own too.
    assert none == ["assistant", "reviewer", "cancel_task"]
    assert every == ["assistant", "reviewer", CALLER, "cluster-15", "cancel_task"]


async def test_a2a_agents_is_the_selection(app) -> None:
    await opened(app, "ops", "x")
    await opened(app, "ops", "p")
    url = "http://test/mcp?agents=assistant&agents=ops/p"
    async with over_http(app, url=url, mode="legacy") as client:
        result = await client.read_resource("a2a://agents/_index.json")
    names = [row["name"] for row in json.loads(result[0].text)]
    assert sorted(names) == ["assistant", "ops/p"]


async def test_an_inbox_tool_sends_mail(app) -> None:
    target = await opened(app, "cluster", "cluster-15")
    sender = await opened(app, "ops", "x")
    headers = {AGENT: sender, MODE: "agents", AGENTS: "*/cluster-*"}
    async with over_http(app, headers, mode="legacy") as client:
        sent = await client.call_tool(
            "cluster-15", {"message": "hi", "wait_seconds": 0}
        )
    assert sent.structured_content["agent"] == "cluster/cluster-15"
    [message] = await mail_of(app, target)
    assert message["from"] == "ops/x"
    assert "hi" in str(message)


async def test_a_send_outside_the_selection_is_a_ghost(app) -> None:
    await opened(app, "ops", "x")
    # Live, so the refusals list it.
    await (await app.resolve(Inboxes)).read(DEFAULT_TENANT, "cluster/cluster-15")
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
    await opened(app, "ops", "x")
    await opened(app, "cluster", "cluster-15")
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
    headers = {MODE: mode, AGENTS: "label:k=v"}
    text = f"Hotline-Agents item 1 'label:k=v' {SHAPE}"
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
    target = await opened(app, "cluster", "cluster-15")
    url = "http://test/mcp?agents=assistant&agents=*/cluster-*"
    async with over_http(app, {MODE: "agents"}, url=url) as client:
        task = await call_tool_task(
            client, "cluster-15", {"message": "hi", "wait_seconds": 0}
        )
        # The send holds for its mail's answer (MCP-12): the mail landing in the
        # box shows the worker matched the whole selection; then it is cancelled.
        landed: list[dict[str, Any]] = []

        async def arrived() -> bool:
            landed[:] = await mail_of(app, target)
            return bool(landed)

        await until(arrived, timeout=ENDS)
        await task.cancel()
    [message] = landed
    assert "hi" in str(message)


async def test_an_answer_outside_the_selection_lands(app) -> None:
    bob = await opened(app, "ops", "bob")
    cluster = await opened(app, "cluster", "cluster-15")
    async with over_http(app, {AGENT: bob}, mode="legacy") as client:
        sent = await client.call_tool(
            "send_message",
            {"to": "cluster/cluster-15", "message": "hi", "wait_seconds": 0},
        )
    task_id = sent.structured_content["task_id"]
    [message] = await mail_of(app, cluster)
    # The answerer selects only the configured agent: bob is outside it.
    async with over_http(
        app, {AGENT: cluster, AGENTS: "assistant"}, mode="legacy"
    ) as c:
        await c.call_tool(
            "send_message",
            {"to": message["from"], "message": "back", "wait_seconds": 0},
        )
    task = await (await app.resolve(Hub)).get(DEFAULT_TENANT, "ops/bob@.other", task_id)
    assert task.state == TaskState.COMPLETED


async def test_a_selection_follows_a_new_name(app) -> None:
    await opened(app, "cluster", "cluster-15")
    headers = {MODE: "agents", AGENTS: "cluster/cluster-*"}
    async with over_http(app, headers, mode="legacy") as client:
        before = [tool.name for tool in await client.list_tools()]
        await opened(app, "cluster", "cluster-16")
        after = [tool.name for tool in await client.list_tools()]
    assert before == ["cluster-15", "cancel_task"]
    # The old inbox lives, so it stays selected (MCP-23).
    assert after == ["cluster-16", "cluster-15", "cancel_task"]


async def test_an_inbox_appearing_leaves_an_exact_tool_as_it_is(app) -> None:
    headers = {MODE: "agents", AGENTS: "reviewer, ops/*"}
    async with over_http(app, headers, mode="legacy") as client:
        before = [tool.name for tool in await client.list_tools()]
        await opened(app, "ops", "reviewer")
        after = [tool.name for tool in await client.list_tools()]
        # The exact item still names the configured agent (offline here), never
        # MCP-24's stale tool.
        text = await refusal(client, "reviewer", {"message": "hi"})
    assert before == ["reviewer", "cancel_task"]
    assert after == ["reviewer", "ops__reviewer", "cancel_task"]
    assert text == "Agent 'reviewer' is currently offline."


async def test_a_plain_item_selects_every_inbox_of_the_name(app) -> None:
    """MAIL-25, MCP-25: a plain item or a glob gives each inbox of a shared name a
    tool named by its full address, never a refused clash; a stale tool's refusal
    lists the full addresses."""
    inboxes = await app.resolve(Inboxes)
    for client in ("claude", "codex"):
        await opened(app, "default", "docs", client)
        await inboxes.read(DEFAULT_TENANT, f"default/docs@.{client}")  # live
    listed = {}
    for agents in ("docs", "*", "default/*"):
        headers = {MODE: "agents", AGENTS: agents}
        async with over_http(app, headers, mode="legacy") as client:
            listed[agents] = [tool.name for tool in await client.list_tools()]
            if agents == "docs":
                text = await refusal(client, "ghost", {"message": "hi"})
    every = ["assistant", "reviewer", CALLER, "docs_codex", "docs_claude"]
    assert listed == {
        "docs": ["docs_codex", "docs_claude", "cancel_task"],
        "*": [*every, "cancel_task"],
        "default/*": [*every, "cancel_task"],
    }
    assert text == (
        "Unknown agent 'ghost'. Available agents in this session's Hotline-Agents "
        "selection: docs@codex, docs@claude. Read a2a://agents/_index.md to inspect."
    )


async def test_a_full_item_selects_one(app) -> None:
    """MAIL-25: its tool sends to that inbox alone."""
    await opened(app, "default", "docs", "claude")
    await opened(app, "default", "docs", "codex")
    headers = {MODE: "agents", AGENTS: "docs@claude"}
    async with over_http(app, headers, mode="legacy") as client:
        names = [tool.name for tool in await client.list_tools()]
        sent = await client.call_tool(
            "docs_claude", {"message": "hi", "wait_seconds": 0}
        )
    assert names == ["docs_claude", "cancel_task"]
    assert sent.structured_content["agent"] == "docs@claude"
    [message] = await mail_of(app, "default/docs", "claude")
    assert "hi" in str(message)
    assert await mail_of(app, "default/docs", "codex") == []


async def test_full_address_tool_names_keep_their_names_under_the_clash_rule(
    engine,
) -> None:
    """MCP-25: the two plain ``docs`` are renamed by the glob rule; the full
    addresses keep theirs."""
    ops = {"name": "docs", "namespace": "ops", "description": "D.", "backend": "main"}
    app = create_app({**engine, "backends": BACKENDS, "agents": [*CONFIGURED, ops]})
    await opened(app, "default", "docs", "claude")
    await opened(app, "default", "docs", "codex")
    await opened(app, "web", "docs")
    headers = {MODE: "agents", AGENTS: "*/*"}
    async with over_http(app, headers, mode="legacy") as client:
        names = [tool.name for tool in await client.list_tools()]
    assert names == [
        "assistant",
        "reviewer",
        "ops__docs",
        CALLER,
        "web__docs",
        "docs_codex",
        "docs_claude",
        "cancel_task",
    ]


async def test_a_tool_name_that_is_hotlines_own_is_left_out(app, caplog) -> None:
    """MCP-25: ``send@message``'s tool would be ``send_message``."""
    await opened(app, "default", "send", "message")
    await opened(app, "default", "send", "other")
    headers = {MODE: "agents", AGENTS: "send"}
    async with over_http(app, headers, mode="legacy") as client:
        names = [tool.name for tool in await client.list_tools()]
    assert names == ["send_other", "cancel_task"]
    assert "send@message" in caplog.text
