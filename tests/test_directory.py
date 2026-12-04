"""The directory: each configured agent's card, and MCP-9's agent checks."""

from __future__ import annotations

from typing import Any, ClassVar, Literal

import pytest

from kubed.hotline.backends import (
    BACKENDS,
    Backend,
    BackendRegistry,
    HttpBackendConfig,
    TurnResult,
    discover,
)
from kubed.hotline.config import AgentEntry
from kubed.hotline.domain import (
    AgentCapabilities,
    AgentOffline,
    AgentSkill,
    TaskState,
    UnknownAgent,
)
from kubed.hotline.hub import Directory
from kubed.hotline.main import create_app

pytestmark = pytest.mark.unit

BACKEND: dict[str, Any] = {
    "name": "main",
    "kind": "openai_responses",
    "url": "http://agents.example.com/{namespace}/{name}/responses",
}


def agent(name: str, namespace: str = "default", **more: Any) -> dict[str, Any]:
    return {
        "name": name,
        "namespace": namespace,
        "description": f"{name} in {namespace}.",
        "backend": "main",
        **more,
    }


ROSTER = [
    agent("assistant"),
    agent("reviewer", enabled=False),
    agent("assistant", "ops"),
]


async def directory(agents: list[dict[str, Any]], backend=BACKEND) -> Directory:
    return await create_app({"backends": [backend], "agents": agents}).resolve(
        Directory
    )


def addresses(cards) -> list[str]:
    return [f"{card.namespace}/{card.name}" for card in cards]


class PlainConfig(HttpBackendConfig):
    kind: Literal["plain"]


class PlainBackend(Backend[PlainConfig]):
    kind: ClassVar[str] = "plain"
    config = PlainConfig
    capabilities = AgentCapabilities(streaming=False, approvals=False)

    async def send(self, agent, task, text, *, progress=None) -> TurnResult:
        return TurnResult(state=TaskState.COMPLETED, status_message=text)


async def never(kind):
    pytest.fail("the directory must not build a backend")


async def test_cards_are_in_config_order_and_filtered() -> None:
    d = await directory(ROSTER)
    assert addresses(await d.cards()) == ["default/assistant", "ops/assistant"]
    assert addresses(await d.cards(status="all")) == [
        "default/assistant",
        "default/reviewer",
        "ops/assistant",
    ]
    assert addresses(await d.cards(status="offline")) == ["default/reviewer"]
    assert await d.cards(status="busy") == []
    assert addresses(await d.cards(kind="openai_responses")) == [
        "default/assistant",
        "ops/assistant",
    ]
    assert await d.cards(kind="nope") == []


async def test_a_card_is_dom_1s() -> None:
    d = await directory([agent("assistant")], {**BACKEND, "stream": True})
    card = await d.card("assistant")
    assert card.title == "assistant"
    assert card.namespace == "default"
    assert card.kind == "openai_responses"
    assert card.status == "online"
    assert card.skills == [
        AgentSkill(id="default", name="assistant", description="assistant in default.")
    ]
    assert card.capabilities == AgentCapabilities(
        streaming=True, multi_turn=True, approvals=True, push_notifications=False
    )
    assert card.metadata == {"backend_streaming": True}


async def test_configured_skills_replace_the_default() -> None:
    skill = {"id": "review", "name": "Review", "description": "Reviews."}
    d = await directory([agent("assistant", title="Helper", skills=[skill])])
    card = await d.card("assistant")
    assert card.title == "Helper"
    assert card.skills == [AgentSkill(**skill)]


async def test_streaming_is_offered_whatever_the_kind_does() -> None:
    with BACKENDS.add("plain", PlainBackend):
        registry = BackendRegistry(
            [PlainConfig(name="p", kind="plain", url="http://x.example.com")],
            [AgentEntry(name="a", description="A.", backend="p")],
            discover(),
            build=never,
        )
        card = await Directory(registry).card("a")
    assert card.capabilities.streaming is True
    assert card.capabilities.approvals is False
    assert card.metadata == {}
    assert PlainBackend.capabilities.streaming is False


@pytest.mark.parametrize(
    ("asked", "namespace"),
    [
        ("assistant", "default"),
        ("default/assistant", "default"),
        ("ops/assistant", "ops"),
    ],
)
async def test_card_takes_an_address(asked: str, namespace: str) -> None:
    card = await (await directory(ROSTER)).card(asked)
    assert (card.namespace, card.name) == (namespace, "assistant")


@pytest.mark.parametrize("asked", ["nope", "ops/nope", "a/b/assistant", ""])
async def test_an_unknown_agent_names_the_available_ones(asked: str) -> None:
    d = await directory(ROSTER)
    with pytest.raises(UnknownAgent) as caught:
        await d.card(asked)
    assert str(caught.value) == (
        f"Unknown agent '{asked}'. Available agents: assistant, ops/assistant. "
        "Call list_agents to inspect."
    )


async def test_with_no_agent_online_none_is_available() -> None:
    d = await directory([agent("x", enabled=False)])
    with pytest.raises(UnknownAgent) as caught:
        await d.card("y")
    assert str(caught.value).endswith(
        "Available agents: none. Call list_agents to inspect."
    )


async def test_require_refuses_an_offline_agent() -> None:
    d = await directory(ROSTER)
    with pytest.raises(AgentOffline) as caught:
        await d.require("reviewer")
    assert str(caught.value) == "Agent 'reviewer' is currently offline."
    assert (await d.card("reviewer")).status == "offline"
    assert (await d.require("ops/assistant")).namespace == "ops"


async def test_list_agents_and_the_roster_serve_the_cards(mcp, http) -> None:
    result = await mcp.server.call_tool("list_agents", {})
    listed = result.structured_content["agents"]
    assert [(a["namespace"], a["name"]) for a in listed] == [("default", "assistant")]
    body = (await http.get("/agents")).json()
    assert [a["name"] for a in body["agents"]] == ["assistant", "reviewer"]
