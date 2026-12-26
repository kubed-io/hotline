"""An agent's ``accepts`` refuses a caller as a ghost (TNT-13, TNT-14, MCP-30): the
same text, whether or not the agent is there, and an answer always lands."""

from __future__ import annotations

from typing import Any

import pytest
from kubed.mcp import ToolError
from kubed.mcp.tasks import Docket

from kubed.hotline.domain import (
    DEFAULT_TENANT,
    EVERY,
    AgentOffline,
    NotAccepted,
    Registration,
    Selection,
    SendRequest,
    TaskState,
    UnknownAgent,
)
from kubed.hotline.hub import Directory, Hub, Mail, Members
from kubed.hotline.main import create_app
from tests.conftest import BACKENDS
from tests.fakes import FakeDocket
from tests.test_visibility import over_http

pytestmark = pytest.mark.unit

AGENTS: list[dict[str, Any]] = [
    {"name": "assistant", "description": "A general assistant.", "backend": "main"},
    {
        "name": "guarded",
        "description": "Takes only the cluster.",
        "backend": "main",
        "accepts": "*/cluster-*",
    },
    {
        "name": "shut",
        "description": "Disabled, and takes only ops.",
        "backend": "main",
        "enabled": False,
        "accepts": "ops/*",
    },
]


@pytest.fixture
def app(engine):
    return create_app({**engine, "backends": BACKENDS, "agents": AGENTS})


@pytest.fixture
async def hub(app) -> Hub:
    app.override(Docket, FakeDocket())
    return await app.resolve(Hub)


@pytest.fixture
async def members(app) -> Members:
    return await app.resolve(Members)


@pytest.fixture
async def directory(app) -> Directory:
    return await app.resolve(Directory)


async def join(
    members: Members,
    address: str,
    *,
    accepts: str | None = None,
    tenant: str = DEFAULT_TENANT,
) -> Any:
    namespace, name = address.split("/")
    return await members.register(
        tenant,
        Registration(namespace=namespace, name=name, accepts=accepts),
    )


async def send(
    hub: Hub,
    caller: str,
    to: str,
    message: str | None = "hi",
    *,
    bound: bool = False,
    tenant: str = DEFAULT_TENANT,
    scope: Selection = EVERY,
    **more: Any,
) -> Any:
    return await hub.accept(
        tenant,
        caller,
        SendRequest(to=to, message=message, **more),
        scope=scope,
        bound=bound,
    )


async def ghost_text(hub: Hub, caller: str, ghost: str, **kw: Any) -> str:
    with pytest.raises(UnknownAgent) as refused:
        await send(hub, caller, ghost, **kw)
    assert not isinstance(refused.value, NotAccepted)
    return str(refused.value)


def ghost_of(text: str, to: str, ghost: str) -> str:
    return text.replace(f"'{to}'", f"'{ghost}'")


async def refused_text(hub: Hub, caller: str, to: str, **kw: Any) -> str:
    with pytest.raises(NotAccepted) as refused:
        await send(hub, caller, to, **kw)
    return str(refused.value)


async def test_a_caller_outside_accepts_is_refused_as_a_ghost(hub) -> None:
    refused = await refused_text(hub, "ops/y", "guarded")
    assert refused == (
        "Unknown agent 'guarded'. Available agents: assistant. "
        "Read a2a://agents/_index.md to inspect."
    )
    assert refused == ghost_of(
        await ghost_text(hub, "ops/y", "ghost"), "ghost", "guarded"
    )


async def test_a_caller_inside_accepts_is_accepted(hub) -> None:
    accepted = await send(hub, "cluster/cluster-15", "guarded")
    assert accepted.record.state == TaskState.SUBMITTED
    assert accepted.record.agent == "default/guarded"


async def test_a_caller_is_matched_by_its_address_bound_or_not(hub, members) -> None:
    await join(members, "ops/x", accepts="ops/p")
    await join(members, "ops/p")
    await join(members, "ops/q")
    assert (await send(hub, "ops/p", "ops/x")).record.agent == "ops/x"
    assert (await send(hub, "ops/p", "ops/x", bound=True)).record.agent == "ops/x"
    await refused_text(hub, "ops/q", "ops/x", bound=True)


async def test_the_listing_leaves_out_agents_that_refuse_the_caller(
    hub, members
) -> None:
    await join(members, "cluster/cluster-15")
    await join(members, "ops/x", accepts="*/cluster-*")
    scope = Selection.parse("*/*")
    listed = "Available agents in this session's Hotline-Agents selection: "
    wanted = f"{listed}assistant, cluster/cluster-15. Read a2a://agents/_index.md to inspect."
    refused = await refused_text(hub, "ops/y", "ops/x", scope=scope)
    assert refused == f"Unknown agent 'ops/x'. {wanted}"
    ghost = await ghost_text(hub, "ops/y", "ops/ghost", scope=scope)
    assert ghost == f"Unknown agent 'ops/ghost'. {wanted}"


async def test_a_disabled_agent_refuses_an_outsider_as_a_ghost(hub) -> None:
    refused = await refused_text(hub, "cluster/c", "shut")
    assert refused == ghost_of(
        await ghost_text(hub, "cluster/c", "ghost"), "ghost", "shut"
    )
    with pytest.raises(AgentOffline, match=r"Agent 'shut' is currently offline\."):
        await send(hub, "ops/y", "shut")


async def test_a_refused_empty_or_follow_up_send_reads_as_a_ghost(hub) -> None:
    want = await refused_text(hub, "ops/y", "guarded")
    assert await refused_text(hub, "ops/y", "guarded", message="") == want
    assert await refused_text(hub, "ops/y", "guarded", message=None) == want
    follow = await refused_text(hub, "ops/y", "guarded", task_id="tsk_" + "0" * 32)
    assert follow == want


async def test_an_answer_passes_accepts(hub, members) -> None:
    await join(members, "ops/x", accepts="*/cluster-*")
    await join(members, "ops/y")
    asked = await send(hub, "ops/x", "ops/y", "question")
    answered = await send(hub, "ops/y", "ops/x", "answer")
    assert answered.record.task_id == asked.record.task_id
    assert answered.record.state == TaskState.COMPLETED
    with pytest.raises(NotAccepted):
        await send(hub, "ops/y", "ops/x", "again")


async def test_a_boxless_member_reads_as_a_ghost_for_the_caller(
    hub, members, monkeypatch
) -> None:
    """A member whose box is gone reads as an agent that is not there, and lists
    only the agents that accept the caller."""
    await join(members, "ops/x", accepts="ops/y")

    async def none(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(Mail, "box_for", none)
    with pytest.raises(UnknownAgent) as refused:
        await send(hub, "ops/y", "ops/x")
    assert str(refused.value) == (
        "Unknown agent 'ops/x'. Available agents: assistant. "
        "Read a2a://agents/_index.md to inspect."
    )


async def test_discovery_is_unchanged(directory) -> None:
    card = await directory.card(DEFAULT_TENANT, "guarded")
    assert card.accepts == "*/cluster-*"
    names = [c.name for c in await directory.cards(DEFAULT_TENANT)]
    assert names == ["assistant", "guarded"]


async def test_a_stale_agent_tool_lists_only_accepting_agents(app, members) -> None:
    await join(members, "ops/x", accepts="*/cluster-*")
    headers = {
        "Hotline-Tools": "agents",
        "Hotline-Agents": "*/*",
        "Hotline-Agent": "ops/y",
    }
    async with over_http(app, headers) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("nobody", {"message": "hi"})
    assert "ops/x" not in str(refused.value)
    assert "Unknown agent 'nobody'" in str(refused.value)
