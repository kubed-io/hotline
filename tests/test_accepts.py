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
    MemberRecord,
    NotAccepted,
    Registration,
    Selection,
    SendRequest,
    TaskState,
    UnknownAgent,
    hash_token,
    new_id,
    utc_now,
)
from kubed.hotline.hub import Directory, Hub, Mail, MemberRecords, Members
from kubed.hotline.main import create_app
from tests.conftest import BACKENDS
from tests.fakes import FakeDocket
from tests.test_visibility import KEY_HEADER, TOKEN_HEADER, over_http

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
PARTY = {"team": "party"}
WORK = "work"
PERSONAL = "personal"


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
    labels: dict[str, str] | None = None,
    tenant: str = DEFAULT_TENANT,
) -> Any:
    namespace, name = address.split("/")
    return await members.register(
        tenant,
        Registration(
            namespace=namespace, name=name, accepts=accepts, labels=labels or {}
        ),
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


async def test_a_members_accepts_match_labels(hub, members) -> None:
    await join(members, "ops/x", accepts="label:team=party")
    await join(members, "ops/p", labels=PARTY)
    await join(members, "ops/q", labels={"team": "ops"})
    accepted = await send(hub, "ops/p", "ops/x", bound=True)
    assert accepted.record.agent == "ops/x"
    refused = await refused_text(hub, "ops/q", "ops/x", bound=True)
    assert refused == ghost_of(
        await ghost_text(hub, "ops/q", "ops/ghost", bound=True), "ops/ghost", "ops/x"
    )


async def test_a_self_asserted_caller_has_no_labels(hub, members) -> None:
    """R2: only a member bound by its key and token lends its labels."""
    await join(members, "ops/x", accepts="label:team=party")
    await join(members, "ops/p", labels=PARTY)
    await refused_text(hub, "ops/p", "ops/x", bound=False)
    assert (await send(hub, "ops/p", "ops/x", bound=True)).record.agent == "ops/x"


async def test_a_self_asserted_address_still_matches_a_name(hub, members) -> None:
    await join(members, "ops/x", accepts="ops/p")
    assert (await send(hub, "ops/p", "ops/x")).record.agent == "ops/x"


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


async def test_accepts_hold_per_tenant(hub, members) -> None:
    await join(members, "ops/p", labels=PARTY, tenant=PERSONAL)
    await join(members, "ops/x", accepts="label:team=party", tenant=WORK)
    await join(members, "ops/x", tenant=PERSONAL)
    with pytest.raises(NotAccepted):
        await send(hub, "ops/p", "ops/x", bound=True, tenant=WORK)
    taken = await send(hub, "ops/p", "ops/x", bound=True, tenant=PERSONAL)
    assert taken.record.tenant == PERSONAL
    # A label read in the request's tenant admits a caller there, not in another.
    await join(members, "ops/p", labels=PARTY, tenant=WORK)
    admitted = await send(hub, "ops/p", "ops/x", bound=True, tenant=WORK)
    assert admitted.record.tenant == WORK


async def test_a_member_that_left_lends_no_labels(hub, members) -> None:
    """A path A worker may carry a member that left after the live call."""
    await join(members, "ops/x", accepts="label:team=party")
    joined = await join(members, "ops/p", labels=PARTY)
    assert (await send(hub, "ops/p", "ops/x", bound=True)).record.agent == "ops/x"
    await members.leave(DEFAULT_TENANT, joined.member_key, joined.member_token)
    await refused_text(hub, "ops/p", "ops/x", bound=True)


async def test_a_bound_members_labels_list_the_agents_that_accept_it(
    hub, members
) -> None:
    """The refusal and the ghost list the agents that accept the caller by label,
    when a key and token proved the member."""
    await join(members, "ops/x", accepts="label:team=party")
    await join(members, "ops/z", accepts="*/cluster-*")
    await join(members, "ops/p", labels=PARTY)
    scope = Selection.parse("*/*")
    refused = await refused_text(hub, "ops/p", "ops/z", bound=True, scope=scope)
    ghost = await ghost_text(hub, "ops/p", "ops/ghost", bound=True, scope=scope)
    assert "assistant, ops/p, ops/x." in refused
    assert refused == ghost_of(ghost, "ops/ghost", "ops/z")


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


async def test_a_configured_address_lends_no_labels(app, hub, members) -> None:
    records = await app.resolve(MemberRecords)
    key = new_id("mbr")
    now = utc_now()
    record = MemberRecord(
        tenant=DEFAULT_TENANT,
        member_key=key,
        namespace="default",
        name="assistant",
        token_hash=hash_token("mtk_x"),
        labels=PARTY,
        joined=True,
        created_at=now,
        updated_at=now,
    )
    await records.write(record)
    await records.claim_name(DEFAULT_TENANT, "default", "assistant", key)
    await records.index(DEFAULT_TENANT, key)
    await join(members, "ops/x", accepts="label:team=party")
    with pytest.raises(NotAccepted):
        await send(hub, "assistant", "ops/x", bound=True)


async def test_no_accepts_reads_no_labels(hub, members, monkeypatch) -> None:
    await join(members, "ops/z")

    async def boom(*args: Any, **kwargs: Any) -> dict[str, str]:
        raise AssertionError("labels were read")

    monkeypatch.setattr(Directory, "_labels_of", boom)
    assert (await send(hub, "ops/y", "assistant", bound=True)).record
    assert (await send(hub, "ops/y", "ops/z", bound=True)).record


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


async def test_an_mcp_send_binds_labels_only_by_key_and_token(app, members) -> None:
    await join(members, "ops/x", accepts="label:team=party")
    party = await join(members, "ops/p", labels=PARTY)
    args = {"to": "ops/x", "message": "hi", "wait_seconds": 0}
    async with over_http(app, {"Hotline-Agent": "ops/p"}) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("send_message", args)
    assert "Unknown agent 'ops/x'" in str(refused.value)
    bound = {KEY_HEADER: party.member_key, TOKEN_HEADER: party.member_token}
    async with over_http(app, bound) as client:
        sent = await client.call_tool("send_message", args)
    assert sent.structured_content["state"]
