"""Live agents end to end (BCK-39): the served app, its one configured agent
``default/assistant``, and the source ``cat`` with ``cat/x`` on the same backends
entry, through MCP, A2A and the plain routes. Nothing inside Hotline is faked:
``OpenAIMock`` is the backend. Each test takes ``engine``, so it runs on the memory
engine and, with a Redis at hand, on Redis too."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.types import TaskState as A2AState
from kubed.mcp import QuickMCP

from kubed.hotline.backends.live import LiveAgent, LiveSource, LiveSources
from kubed.hotline.hub import LiveRecords
from kubed.hotline.main import create_app
from tests.a2a_sdk import a2a_send
from tests.mock_backends import OpenAIMock
from tests.served import (
    AGENTS,
    BACKENDS,
    BASE,
    ENDS,
    Served,
    config,
    posts,
    serving,
    stored,
)

pytestmark = pytest.mark.unit

ASSISTANT = AGENTS[0]
# A live agent sets no model (BCK-39): its backends entry does.
OPENAI = {**BACKENDS[0], "model": "gpt-5"}
MODE, SELECT = "Hotline-Tools", "Hotline-Agents"


def app_of(engine: dict[str, Any], assistant: dict[str, Any] = ASSISTANT) -> QuickMCP:
    app = create_app({**config(engine), "backends": [OPENAI], "agents": [assistant]})
    app.override(LiveSources, LiveSources((LiveSource("cat", "cat", None, ()),)))
    return app


@asynccontextmanager
async def live(
    engine: dict[str, Any], app: QuickMCP, mock: OpenAIMock, name: str = "x"
) -> AsyncIterator[Served]:
    """Serves ``app`` with ``cat/<name>`` stored before it starts, so its loader
    holds it before the first request."""
    records = await app_of(engine).resolve(LiveRecords)
    await records.replace("cat", [LiveAgent(name=name, backend="openai")])
    async with serving(app, mock) as served, asyncio.timeout(ENDS):
        yield served


async def tools(served: Served, headers: dict[str, str]) -> list[str]:
    async with served.mcp({MODE: "agents", **headers}, mode="legacy") as client:
        return [tool.name for tool in await client.list_tools()]


async def test_a_live_agent_is_listed_and_selected_only_by_an_item(engine) -> None:
    async with live(engine, app_of(engine), OpenAIMock()) as served:
        async with served.mcp(mode="legacy") as client:
            index = (await client.read_resource("a2a://agents/_index.md"))[0].text
        listed = (await served.http.get("/agents")).json()["agents"]
        none = await tools(served, {})
        cat = await tools(served, {SELECT: "cat/*"})
        every = await tools(served, {SELECT: "*/*"})
    [row] = [line for line in index.splitlines() if "cat/x" in line]
    assert "(online)" in row
    assert {(a["namespace"], a["name"], a["status"]) for a in listed} >= {
        ("cat", "x", "online")
    }
    # MCP-23: no selection is the configured agents; any item that selects one
    # lists a live agent's tool, */* too (which reaches the caller's inbox).
    assert none == ["assistant", "cancel_task"]
    assert cat == ["x", "cancel_task"]
    assert every == ["assistant", "x", "tester", "cancel_task"]


async def test_a_live_agent_answers_and_a_bare_name_stays_in_default(engine) -> None:
    app, mock = app_of(engine), OpenAIMock()
    async with live(engine, app, mock, name="assistant") as served:
        async with served.mcp(mode="legacy") as client:
            sent = []
            for to in ("cat/assistant", "assistant"):
                args = {"to": to, "message": "hi"}
                sent.append(
                    (await client.call_tool("send_message", args)).structured_content
                )
                sent[-1]["seen"] = len(posts(mock))
        agents = [(await stored(app, out["task_id"])).agent for out in sent]
    assert [(o["state"], o["message"], o["seen"]) for o in sent] == [
        ("completed", "turn 1", 1),
        ("completed", "turn 1", 2),
    ]
    # MAIL-2: a bare name is in default, beside a live agent of the same name.
    assert agents == ["cat/assistant", "default/assistant"]


async def test_the_a2a_door_serves_a_live_agent(engine) -> None:
    mock = OpenAIMock()
    async with live(engine, app_of(engine), mock) as served:
        fetched = await served.http.get("/agents/cat/x/.well-known/agent-card.json")
        resolver = A2ACardResolver(served.http, f"{BASE}/agents/cat/x")
        card = await resolver.get_agent_card()
        client = ClientFactory(
            ClientConfig(httpx_client=served.http, streaming=False)
        ).create(card)
        task = await a2a_send(client, "hi")
        seen = posts(mock)
    assert (fetched.status_code, fetched.json()["name"]) == (200, "x")
    [interface] = [
        i for i in card.supported_interfaces if i.protocol_binding == "JSONRPC"
    ]
    assert interface.url == f"{BASE}/agents/cat/x/a2a"
    assert task.status.state == A2AState.TASK_STATE_COMPLETED
    assert [post.json["input"] for post in seen] == ["hi"]


async def test_the_catalog_default_card_and_health_never_name_one(engine) -> None:
    async with live(engine, app_of(engine), OpenAIMock()) as served:
        catalog = (await served.http.get("/.well-known/ai-catalog.json")).json()
        default = await served.http.get("/.well-known/agent-card.json")
        health = (await served.http.get("/health")).json()
    disabled = app_of(engine, {**ASSISTANT, "enabled": False})
    async with live(engine, disabled, OpenAIMock()) as served:
        offline = await served.http.get("/.well-known/agent-card.json")
    # A2A-24, A2A-6, HTTP-1: the configured agents only.
    assert [e["displayName"] for e in catalog["entries"]] == ["assistant"]
    assert (default.status_code, default.json()["name"]) == (200, "assistant")
    assert health["components"]["agents"] == {
        "assistant": {"kind": "openai_responses", "status": "online"}
    }
    # The sole configured agent is the default whatever its status (A2A-6): its
    # card is offline, so there is none, and never cat/x's.
    assert offline.status_code == 404
