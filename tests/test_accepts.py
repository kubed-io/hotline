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
    Selection,
    SendRequest,
    TaskState,
    UnknownAgent,
)
from kubed.hotline.hub import Directory, Hub, Inboxes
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
async def directory(app) -> Directory:
    return await app.resolve(Directory)


async def send(
    hub: Hub,
    caller: str,
    to: str,
    message: str | None = "hi",
    *,
    tenant: str = DEFAULT_TENANT,
    scope: Selection = EVERY,
    **more: Any,
) -> Any:
    return await hub.accept(
        tenant,
        caller,
        SendRequest(to=to, message=message, **more),
        scope=scope,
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
        "Chats' inboxes take mail too. Read a2a://agents/_index.md to see them all."
    )
    assert refused == ghost_of(
        await ghost_text(hub, "ops/y", "ghost"), "ghost", "guarded"
    )


async def test_a_caller_inside_accepts_is_accepted(hub) -> None:
    accepted = await send(hub, "cluster/cluster-15", "guarded")
    assert accepted.record.state == TaskState.SUBMITTED
    assert accepted.record.agent == "default/guarded"


async def test_an_answer_passes_the_askers_accept_list(app, hub) -> None:
    """TNT-14: mail sent as ``default/guarded`` is answered by ``to="guarded"`` with no
    ``task_id``, from a caller its ``accepts`` leave out."""
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "ops/x")
    asked = await send(hub, "default/guarded", "ops/x", "q")
    answer = await send(hub, "ops/x", "guarded", "a")
    assert answer.record.task_id == asked.record.task_id
    assert answer.record.state == TaskState.COMPLETED


async def test_the_listing_leaves_out_agents_that_refuse_the_caller(app, hub) -> None:
    await (await app.resolve(Inboxes)).read(DEFAULT_TENANT, "cluster/cluster-15")
    scope = Selection.parse("*/*")
    listed = "Available agents in this session's Hotline-Agents selection: "
    wanted = f"{listed}assistant, cluster/cluster-15. Read a2a://agents/_index.md to inspect."
    refused = await refused_text(hub, "ops/y", "guarded", scope=scope)
    assert refused == f"Unknown agent 'guarded'. {wanted}"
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


async def test_discovery_is_unchanged(directory) -> None:
    card = await directory.card(DEFAULT_TENANT, "guarded")
    assert card.accepts == "*/cluster-*"
    names = [c.name for c in await directory.cards(DEFAULT_TENANT)]
    assert names == ["assistant", "guarded"]


async def test_a_stale_agent_tool_lists_only_accepting_agents(app) -> None:
    headers = {
        "Hotline-Tools": "agents",
        "Hotline-Agents": "*/*",
        "Hotline-Agent": "ops/y",
    }
    async with over_http(app, headers) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("nobody", {"message": "hi"})
    assert "guarded" not in str(refused.value)
    assert "Unknown agent 'nobody'" in str(refused.value)


async def test_an_accept_list_with_a_full_address_takes_only_that_caller(
    engine,
) -> None:
    """MAIL-25, TNT-12: a full entry takes its caller while its name has one inbox,
    and still only that one once the name is shared; a plain entry takes both."""
    agents = [
        {
            "name": "full",
            "description": "F.",
            "backend": "main",
            "accepts": "docs@claude",
        },
        {"name": "plain", "description": "P.", "backend": "main", "accepts": "docs"},
    ]
    app = create_app({**engine, "backends": BACKENDS, "agents": agents})
    directory, inboxes = await app.resolve(Directory), await app.resolve(Inboxes)
    claude, codex = "default/docs@.claude", "default/docs@.codex"
    await inboxes.touch(DEFAULT_TENANT, claude)
    alone = await directory.require(DEFAULT_TENANT, "full", caller=claude)
    await inboxes.touch(DEFAULT_TENANT, codex)
    plain = [
        (await directory.require(DEFAULT_TENANT, "plain", caller=c)).name
        for c in (claude, codex)
    ]
    shared = await directory.require(DEFAULT_TENANT, "full", caller=claude)
    with pytest.raises(NotAccepted):
        await directory.require(DEFAULT_TENANT, "full", caller=codex)
    assert (alone.name, shared.name, plain) == ("full", "full", ["plain", "plain"])
