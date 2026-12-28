"""Behind a gateway, every address Hotline sends carries the request's prefix (MCP-20,
MCP-22, MCP-33, MCP-39, #66), and a text kubed-mcp serves unwritten names no address at all.

kubed-mcp writes the instructions, the tool descriptions, a path B result, the library's
JSON and indexes, and the skill. Hotline writes the rest itself (GW-11): a path A
result, every refusal ``refusals()`` raises, and the ``NO_A2A`` reason. Behind ``hl+``,
never ``hotline+``, whose skill address kubed-mcp leaves unwritten (quick-mcp#205).
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import pytest
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import QuickMCP, ToolError
from kubed.mcp.bus import Bus
from kubed.mcp.protocol import MCPError
from kubed.mcp.store import StoreUnavailable

from kubed.hotline.domain import DEFAULT_TENANT
from kubed.hotline.hub import Inboxes, TaskRecords
from kubed.hotline.main import create_app
from kubed.hotline.mcp.hints import TASK_HINT
from tests.conftest import AGENTS, BACKENDS
from tests.fakes import Scripted, closed
from tests.test_hints import ENDS, OFF, links_of
from tests.test_inbox import SECRET_URL
from tests.test_visibility import over_http

pytestmark = pytest.mark.unit

PREFIX = "hl+"
P = {"Hotline-Resource-Prefix": PREFIX}
# An a2a:// address no prefix is written into.
PLAIN = re.compile(r"(?<![A-Za-z0-9+.-])a2a://")
VSCODE = "http://test/mcp?client=vscode"  # the resource tools are listed too
AGENTS_MODE = {"Hotline-Tools": "agents", "Hotline-Agents": "assistant"}


@pytest.fixture
def served(app, scripted: Scripted) -> QuickMCP:
    """The app, ``scripted`` answering for every agent (as ``test_visibility``'s)."""
    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app.override(OpenAIResponsesBackend, scripted)
    return app


def blocks_of(result: Any) -> list[str]:
    """Every text and uri in ``result``'s content, and its structured content."""
    said = [str(b.uri) if b.type == "resource_link" else b.text for b in result.content]
    return [*said, json.dumps(result.structured_content)]


async def inbox_x(served: QuickMCP) -> None:
    """``ops/x``'s inbox, as a test client of that name with no sign-in makes it
    (AUTH-3), which mail is sent to."""
    await (await served.resolve(Inboxes)).touch(DEFAULT_TENANT, "ops/x@.other")


async def still_working(
    served: QuickMCP,
    path: str,
    headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    """A mail send to ``ops/x`` that stays ``submitted``, on ``path``: path A returns
    it so only when the bus closes under its hold (the hub stopping)."""
    sent = {"to": "ops/x", "message": "hi", "wait_seconds": 0}
    if path == "A":
        async with over_http(served, headers) as client:
            monkeypatch.setattr(Bus, "wait_for", closed)
            task = await call_tool_task(client, "send_message", sent)
            return await asyncio.wait_for(task.result(), ENDS)
    async with over_http(served, {**headers, **OFF}) as client:
        return await client.call_tool("send_message", sent)


@pytest.mark.parametrize("path", ["A", "B"])
async def test_a_working_task_s_addresses_carry_the_prefix_on_both_paths(
    served, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Focus 3: kubed-mcp writes no path A result, so Hotline writes it, and
    path B's second write leaves it as it is."""
    await inbox_x(served)
    r = await still_working(served, path, P, monkeypatch)
    task_id = r.structured_content["task_id"]
    address = f"{PREFIX}a2a://tasks/{task_id}"
    [link] = links_of(r)
    assert str(link.uri) == address
    assert r.content[-1].text == f"{address}: {TASK_HINT}"
    status = f"Still working; read {address}?wait=30 for completion."
    assert r.structured_content["status_message"] == status
    assert json.loads(r.content[0].text)["status_message"] == status
    for said in blocks_of(r):
        assert "hl+hl+" not in said
        assert PLAIN.search(said) is None, said


async def test_a_working_task_s_read_carries_the_prefix(
    served, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MCP-18: the read's hint is written once, as kubed-mcp writes the library's
    JSON too."""
    await inbox_x(served)
    r = await still_working(served, "B", P, monkeypatch)
    task_id = r.structured_content["task_id"]
    async with over_http(served, {**P, **OFF}) as client:
        [got] = await client.read_resource(f"{PREFIX}a2a://tasks/{task_id}")
    assert json.loads(got.text)["status_message"] == (
        f"Still working; read {PREFIX}a2a://tasks/{task_id}?wait=30 for completion."
    )
    assert "hl+hl+" not in got.text


@pytest.mark.parametrize("path", ["A", "B"])
async def test_with_no_prefix_nothing_is_written(
    served, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await inbox_x(served)
    r = await still_working(served, path, {}, monkeypatch)
    task_id = r.structured_content["task_id"]
    [link] = links_of(r)
    assert str(link.uri) == f"a2a://tasks/{task_id}"
    assert r.structured_content["status_message"] == (
        f"Still working; read a2a://tasks/{task_id}?wait=30 for completion."
    )
    assert not [said for said in blocks_of(r) if PREFIX in said]


async def test_next_s_uri_carries_the_prefix(served) -> None:
    """kubed-mcp writes the library's JSON: ``next``'s ``uri`` is in the prefix."""
    await inbox_x(served)
    async with over_http(served, {**P, **OFF}) as client:
        sent = await client.call_tool(
            "send_message", {"to": "ops/x", "message": "hi", "wait_seconds": 0}
        )
    async with over_http(served, {**P, "Hotline-Agent": "ops/x"}) as client:
        got = await client.read_resource(f"{PREFIX}a2a://inbox/next")
    task_id = sent.structured_content["task_id"]
    assert json.loads(got[0].text)["uri"] == f"{PREFIX}a2a://inbox/{task_id}"


UNLISTED = f"Read {PREFIX}a2a://agents/_index.md to see them all."
# Under a selection, as the agents mode is (MCP-24).
INSPECT = f"Read {PREFIX}a2a://agents/_index.md to inspect."


@pytest.mark.parametrize("path", ["A", "B"])
async def test_the_unknown_agent_refusal_carries_the_prefix(mcp, path: str) -> None:
    sent = {"to": "nobody", "message": "x"}
    headers = P if path == "A" else {**P, **OFF}
    async with over_http(mcp, headers) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("send_message", sent)
    assert str(refused.value).startswith("Unknown agent 'nobody'.")
    assert str(refused.value).endswith(UNLISTED)


async def test_the_agents_mode_s_unknown_agent_carries_the_prefix(mcp) -> None:
    async with over_http(mcp, {**AGENTS_MODE, **P}) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("nobody", {"message": "x"})
    assert str(refused.value).startswith("Unknown agent 'nobody'.")
    assert str(refused.value).endswith(INSPECT)


def poll_down(task_id: str) -> str:
    return f"Hotline's store can't be reached; read {PREFIX}a2a://tasks/{task_id}."


async def test_a_refusal_after_the_accept_carries_the_prefix_on_path_b(
    served, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Focus 4: the store fails while path B waits on the task it accepted."""

    async def wait(self: TaskRecords, *args: Any, **kwargs: Any) -> Any:
        raise StoreUnavailable(SECRET_URL)

    monkeypatch.setattr(TaskRecords, "wait", wait)
    async with over_http(served, {**P, **OFF}) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("send_message", {"to": "assistant", "message": "x"})
    said = str(refused.value)
    [task_id] = re.findall(r"tsk_[0-9a-z]+", said)
    assert said == poll_down(task_id)
    assert "user:pass" not in said


async def test_a_refusal_after_the_accept_carries_the_prefix_on_path_a(
    served, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Focus 4, path A: the turn's claim fails after ``accept`` created the
    task, on the worker, where kubed-mcp writes nothing."""

    async def update(self: TaskRecords, *args: Any, **kwargs: Any) -> Any:
        raise StoreUnavailable(SECRET_URL)

    monkeypatch.setattr(TaskRecords, "update", update)
    async with over_http(served, P) as client:
        task = await call_tool_task(
            client, "send_message", {"to": "assistant", "message": "x"}
        )
        with pytest.raises(ToolError) as refused:
            await asyncio.wait_for(task.result(), ENDS)
    said = str(refused.value)
    [task_id] = re.findall(r"tsk_[0-9a-z]+", said)
    assert said == poll_down(task_id)


async def test_the_no_a2a_miss_carries_the_prefix() -> None:
    app = create_app(
        {"backends": BACKENDS, "agents": AGENTS, "a2a": {"enabled": False}}
    )
    async with over_http(app, P) as client:
        with pytest.raises(MCPError) as missed:
            await client.read_resource(f"{PREFIX}a2a://agents/default/assistant")
    assert missed.value.error.message.endswith(
        f"{PREFIX}a2a://agents/_index.md lists the agents."
    )


def callers() -> dict[str, dict[str, str]]:
    """Each sending mode, behind ``P``."""
    return {"directory": P, "agents": {**P, **AGENTS_MODE}}


async def test_no_unwritten_text_names_an_address(served) -> None:
    """MCP-8, MCP-19: kubed-mcp writes no input-schema description and no
    ``resources/list`` description, so neither names an a2a:// address at all."""
    for who, headers in callers().items():
        for url in ("http://test/mcp", VSCODE):
            async with over_http(served, headers, url=url) as client:
                tools = await client.list_tools()
                resources = await client.list_resources()
                templates = await client.list_resource_templates()
            for tool in tools:
                assert "a2a://" not in json.dumps(tool.input_schema), (who, tool.name)
            for listed in (*resources, *templates):
                said = listed.description or ""
                assert "a2a://" not in said, (who, listed.name)


async def test_every_written_text_carries_the_prefix(served) -> None:
    """The instructions, each tool's description, the indexes and the skill, behind
    ``hl+``: no a2a:// address is left plain, and none is written twice."""
    texts: dict[str, str] = {}
    for who, headers in callers().items():
        async with over_http(served, headers, url=VSCODE) as client:
            texts[f"{who} instructions"] = client.instructions or ""
            for tool in await client.list_tools():
                texts[f"{who} {tool.name}"] = tool.description or ""
            index = await client.read_resource(f"{PREFIX}a2a://agents/_index.md")
            texts[f"{who} agents index"] = index[0].text
            skill = await client.read_resource("skill://hl/hotline/hotline/SKILL.md")
            texts[f"{who} skill"] = skill[0].text
            listen = await client.read_resource("skill://hl/hotline/listen/SKILL.md")
            texts[f"{who} listen skill"] = listen[0].text
            inbox = await client.read_resource(f"{PREFIX}a2a://inbox/_index.md")
            texts[f"{who} inbox index"] = inbox[0].text
    assert f"{PREFIX}a2a://inbox/next" in texts["directory inbox index"]
    assert f"{PREFIX}a2a://agents/" in texts["directory agents index"]
    assert f"{PREFIX}a2a://agents/_index.md" in texts["directory send_message"]
    assert f"{PREFIX}a2a://inbox/_listen" in texts["directory listen skill"]
    for name, text in texts.items():
        assert PLAIN.search(text) is None, name
        assert "hl+hl+" not in text, name
