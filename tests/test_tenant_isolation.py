"""Two tenants never cross, on every door (TNT-4, TNT-5, TNT-8, TNT-15, MCP-29).

Two tenants, ``work`` and ``personal``, hold the same names: the configured agent
``assistant``, an inbox ``repo/peer`` and a caller ``alice``. Each test goes in by
the doors a client has (MCP, ``/agents``, A2A, the CLI) and
asks what the other tenant can see, take or change: nothing, and the text it is
refused with is the one an unknown id or name gets. The module takes ``engine``, so
it runs on the memory engine and on Redis.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from kubed.mcp import ToolError
from kubed.mcp.protocol import MCPError
from kubed.mcp.queue import Inbox
from kubed.mcp.store import Store

from kubed.hotline.domain import (
    SendRequest,
    TaskNotFound,
    TaskQuery,
    TaskState,
)
from kubed.hotline.hub import Hub, Inboxes, Mail, TaskRecords, work
from kubed.hotline.hub.records import box_name
from kubed.hotline.main import create_app
from tests.a2a_client import rpc
from tests.conftest import BACKENDS
from tests.fakes import completed, until, wire
from tests.test_visibility import over_http

pytestmark = pytest.mark.unit

WORK, PERSONAL = "work", "personal"
TENANTS = (WORK, PERSONAL)
THEIRS = {WORK: PERSONAL, PERSONAL: WORK}
TENANT = "Hotline-Tenant"
AGENT = "Hotline-Agent"
NEXT = "a2a://inbox/next"
ENDS = 5.0
PEER_A2A = "/agents/repo/peer/a2a"
UNKNOWN_TASK = "Task '{}' not found."
STILL = {"returnImmediately": True}

SHARED = {"name": "assistant", "description": "Anywhere.", "backend": "main"}
WORKER = {
    "name": "wk",
    "description": "Only in work.",
    "backend": "main",
    "tenants": [WORK],
}
# Each tenant holds ``peer`` (the same name twice) and one inbox of its own.
INBOXES = {
    WORK: ["peer", "asker", "workonly"],
    PERSONAL: ["peer", "asker", "homeonly"],
}
# The caller ``alice`` has an inbox in each tenant it reads (MAIL-23).
NAMES = {
    WORK: {"assistant", "wk", "peer", "asker", "workonly", "alice"},
    PERSONAL: {"assistant", "peer", "asker", "homeonly", "alice"},
}
ONLY = {WORK: "workonly", PERSONAL: "homeonly"}
# ``alice``'s identity on each door, with no sign-in (AUTH-3, AUTH-4).
MCP_ALICE, A2A_ALICE = "default/alice@.other", "default/alice@.a2a"


@pytest.fixture
def app(engine):
    config = {
        **engine,
        "backends": BACKENDS,
        "agents": [SHARED, WORKER],
        "a2a": {"default_agent": "wk"},
    }
    return create_app(config)


@pytest.fixture
async def world(app, hub: Hub) -> dict[str, dict[str, str]]:
    """Each tenant's inboxes, made as a test client of each name makes it:
    ``world[tenant][name]`` is the identity (AUTH-3)."""
    inboxes = await app.resolve(Inboxes)
    made: dict[str, dict[str, str]] = {}
    for tenant in TENANTS:
        made[tenant] = {}
        for name in INBOXES[tenant]:
            await inboxes.touch(tenant, f"repo/{name}@.other")
            made[tenant][name] = f"repo/{name}@.other"
    return made


@pytest.fixture
async def web(app, hub: Hub) -> AsyncIterator[httpx2.AsyncClient]:
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def headers(tenant: str | None, **more: str) -> dict[str, str]:
    return ({TENANT: tenant} if tenant else {}) | {AGENT: "alice"} | more


def mcp_in(app, tenant: str | None, **more: str):
    return over_http(app, headers(tenant, **more))


def plain_in(app, tenant: str | None):
    """A client without tasks: its send is path B, which returns the mail waiting
    (as an MCP task it would hold for the answer)."""
    return over_http(app, headers(tenant), mode="legacy")


def a2a_message(text: str = "hi", **more: Any) -> dict[str, Any]:
    message = {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": text}]}
    return {"message": message, **more}


def names_of(rows: list[dict[str, Any]]) -> set[str]:
    return {r["name"] for r in rows}


AGENTS_SEEN = (
    "assistant",
    "wk",
    "repo/peer@.other",
    "repo/asker@.other",
    "repo/same@.other",
    "repo/workonly@.other",
    "repo/homeonly@.other",
)


async def tasks_of(
    records: TaskRecords, tenant: str, caller: str = "default/alice"
) -> list[Any]:
    """Every task ``caller`` has in ``tenant``, whichever agent it is to."""
    found: list[Any] = []
    for agent in AGENTS_SEEN:
        page = await records.list(tenant, caller, TaskQuery(agent=agent))
        found.extend(page.tasks)
    return found


async def keys_of(store: Store) -> set[str]:
    return {k async for k in store.keys("")}


# The directory (TNT-4, TNT-5, TNT-6).


async def test_each_door_lists_only_its_tenants_agents(app, world, web) -> None:
    for tenant in TENANTS:
        want = NAMES[tenant]
        # a2a://agents, the agents mode's tools, and the cards.
        async with mcp_in(app, tenant) as client:
            rows = json.loads(
                (await client.read_resource("a2a://agents/_index.json"))[0].text
            )
            assert {r["uri"].rsplit("/", 1)[1] for r in rows} == want
        async with mcp_in(app, tenant, **{"Hotline-Tools": "agents"}) as client:
            tools = {t.name for t in await client.list_tools()}
        assert {"assistant", "wk"} & tools == {"assistant", "wk"} & want
        assert not tools & ({"workonly", "homeonly"} - want)
        # GET /agents.
        body = (
            await web.get("/agents", params={"status": "all"}, headers={TENANT: tenant})
        ).json()
        assert names_of(body["agents"]) == want
        # The card of each agent, in this tenant and in the other.
        for name in ("workonly", "homeonly", "wk"):
            path = f"/agents/{name}/.well-known/agent-card.json"
            if name in ("workonly", "homeonly"):
                path = f"/agents/repo/{name}/.well-known/agent-card.json"
            card = await web.get(path, headers={TENANT: tenant})
            assert (card.status_code == 200) == (name in want), (tenant, name)
            if card.status_code == 200:
                interface = card.json()["supportedInterfaces"][0]
                assert interface["tenant"] == tenant
            else:
                assert card.json()["error"] == "not_found"
                assert tenant not in card.text and THEIRS[tenant] not in card.text
        async with mcp_in(app, tenant) as client:
            for name in ("workonly", "homeonly"):
                uri = f"a2a://agents/repo/{name}"
                reading = client.read_resource(uri)
                if name in want:
                    assert name in (await reading)[0].text
                else:
                    # Another tenant's agent is the plain miss: it names nothing.
                    with pytest.raises(MCPError) as lost:
                        await reading
                    assert lost.value.error.message == f"Resource not found: '{uri}'"
    # The A2A root card is the default agent's, and ``wk`` is in work only.
    root = "/.well-known/agent-card.json"
    work_root = await web.get(root, headers={TENANT: WORK})
    assert work_root.status_code == 200
    assert work_root.json()["supportedInterfaces"][0]["tenant"] == WORK
    gone = await web.get(root, headers={TENANT: PERSONAL})
    assert (gone.status_code, gone.json()["detail"]) == (404, "No default agent.")


async def test_an_unknown_agent_names_only_its_tenants_agents(
    app, world, web, docket
) -> None:
    for tenant in TENANTS:
        other = ONLY[THEIRS[tenant]]
        async with mcp_in(app, tenant) as client:
            with pytest.raises(ToolError) as refused:
                await client.call_tool("send_message", {"to": "ghost", "message": "x"})
        text = str(refused.value)
        listed = re.search(r"Available agents: ([^.]*)\.", text)
        assert listed is not None, text
        shown = {n.split("/")[-1].strip() for n in listed.group(1).split(",")}
        assert shown <= NAMES[tenant] and other not in text and shown
        # The A2A refusal has a fixed text and lists nothing.
        sent = await rpc(
            web,
            "SendMessage",
            a2a_message(),
            path="/agents/repo/ghost/a2a",
            headers={TENANT: tenant},
        )
        assert sent.status_code == 404 and other not in sent.text
    # The other tenant's own inbox is as unknown as a ghost.
    async with mcp_in(app, PERSONAL) as client:
        with pytest.raises(ToolError, match="Available agents"):
            await client.call_tool(
                "send_message", {"to": "repo/workonly", "message": "x"}
            )
    assert docket.added == []


# Send (TNT-4, MCP-29).


async def send_work(
    app, web, world, door: str, tenant: str, to: str = "repo/peer"
) -> str:
    """One send to ``to`` in ``tenant`` through ``door``; the task id."""
    if door == "mcp":
        # Mail to an inbox is path B (as an MCP task it would hold for the answer);
        # a configured agent's turn is path A.
        opened = plain_in if to == "repo/peer" else mcp_in
        async with opened(app, tenant) as client:
            sent = await client.call_tool(
                "send_message", {"to": to, "message": "hi", "wait_seconds": 0}
            )
        return sent.structured_content["task_id"]
    answer = await rpc(
        web,
        "SendMessage",
        a2a_message(configuration=STILL),
        path=f"/agents/{to}/a2a",
        headers=headers(tenant),
    )
    return answer.json()["result"]["task"]["id"]


@pytest.mark.parametrize("sender", TENANTS)
@pytest.mark.parametrize("door", ["mcp", "a2a"])
async def test_a_send_in_one_tenant_never_reaches_the_other(
    app, world, web, store, records, door, sender
) -> None:
    theirs = THEIRS[sender]
    before = await keys_of(store)
    task_id = await send_work(app, web, world, door, sender)
    # The other tenant's inboxes are empty, and it has no such task, index or key.
    inbox = await app.resolve(Inbox)
    for name in INBOXES[theirs]:
        assert await inbox.size(box_name(theirs, world[theirs][name])) == 0
    for caller in (
        MCP_ALICE,
        A2A_ALICE,
        "repo/workonly@.other",
        "repo/homeonly@.other",
    ):
        assert await tasks_of(records, theirs, caller) == []
    assert await records.get(theirs, task_id) is None
    mine = await records.get(sender, task_id)
    assert mine is not None and mine.tenant == sender
    # Everything the send wrote is under the sender's tenant.
    wrote = await keys_of(store) - before
    assert wrote
    for key in wrote:
        assert key.startswith((f"t:{sender}:", f"inbox:t:{sender}:")), key
    assert not any(f"t:{theirs}:task:" in k for k in await keys_of(store))
    # The sender's peer holds the one message.
    peer = world[sender]["peer"]
    assert await inbox.size(box_name(sender, peer)) == 1


# An inbox's name in another tenant (TNT-4).


async def test_a_take_is_in_its_tenant(app, world, web) -> None:
    await send_work(app, web, world, "mcp", WORK)
    inbox = await app.resolve(Inbox)
    box = box_name(WORK, world[WORK]["peer"])
    # The work inbox's name in personal takes nothing; the mail stays.
    async with mcp_in(app, PERSONAL, **{AGENT: "repo/peer"}) as client:
        got = json.loads((await client.read_resource(NEXT))[0].text)
    assert got == {"message": None, "uri": None, "waiting": 0}
    assert await inbox.size(box) == 1


async def test_the_inbox_reads_in_its_tenant(app, world, web) -> None:
    await send_work(app, web, world, "mcp", WORK)
    there = world[PERSONAL]["peer"]
    async with mcp_in(app, WORK, **{AGENT: "repo/peer"}) as client:
        got = json.loads((await client.read_resource(NEXT))[0].text)
    assert got["message"]["text"] == "hi"
    inbox = await app.resolve(Inbox)
    assert await inbox.size(box_name(PERSONAL, there)) == 0


# Get, list, cancel and subscribe (MCP-29, A2A-3, A2A-4).


async def test_a_task_cannot_be_read_listed_cancelled_or_subscribed_from_another_tenant(
    app, world, web, records
) -> None:
    # One task a door: each door's probes act on its own (AUTH-4).
    over_mcp = await send_work(app, web, world, "mcp", WORK)
    over_a2a = await send_work(app, web, world, "a2a", WORK)
    unknown = UNKNOWN_TASK.format(over_mcp)
    async with mcp_in(app, PERSONAL) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("cancel_task", {"task_id": over_mcp})
        assert unknown in str(refused.value)
        with pytest.raises(Exception, match="not found") as missed:
            await client.read_resource(f"a2a://tasks/{over_mcp}")
        assert str(missed.value) == f"Resource not found: 'a2a://tasks/{over_mcp}'"
    other = {TENANT: PERSONAL, AGENT: "alice"}
    for method, params in (
        ("GetTask", {"id": over_a2a}),
        ("CancelTask", {"id": over_a2a}),
        ("SubscribeToTask", {"id": over_a2a}),
    ):
        answer = await rpc(web, method, params, path=PEER_A2A, headers=other)
        assert answer.json()["error"] == {
            "code": -32001,
            "message": UNKNOWN_TASK.format(over_a2a),
        }, method
    listed = await rpc(web, "ListTasks", {}, path=PEER_A2A, headers=other)
    assert listed.json()["result"]["tasks"] == []
    # The tasks are as they were, and work still has them, through every read.
    for task_id in (over_mcp, over_a2a):
        stored = await records.get(WORK, task_id)
        assert stored is not None and stored.state == TaskState.SUBMITTED
        assert stored.status_message is None
    mine = {TENANT: WORK, AGENT: "alice"}
    got = await rpc(web, "GetTask", {"id": over_a2a}, path=PEER_A2A, headers=mine)
    assert got.json()["result"]["id"] == over_a2a
    seen = await rpc(web, "ListTasks", {}, path=PEER_A2A, headers=mine)
    assert [t["id"] for t in seen.json()["result"]["tasks"]] == [over_a2a]
    async with mcp_in(app, WORK) as client:
        got = await client.read_resource(f"a2a://tasks/{over_mcp}")
        assert json.loads(got[0].text)["state"] == "submitted"


# Contexts (MCP-29, A2A-9).


async def test_a_context_id_is_not_portable_across_tenants(
    app, world, web, hub, docket, scripted
) -> None:
    wire(docket, hub)
    scripted.results = [completed("w"), completed("w"), completed("again")]
    # Each door's ``alice`` is its own caller (AUTH-4): its context is seeded under
    # the identity that probes with it.
    contexts: dict[str, str] = {}
    for caller in (MCP_ALICE, A2A_ALICE):
        done = await hub.send(WORK, caller, SendRequest(to="assistant", message="a"))
        assert done.state == TaskState.COMPLETED
        contexts[caller] = done.context_id
    # The id in personal is no context there: the unknown-context text, over MCP
    # and A2A.
    context = contexts[MCP_ALICE]
    async with mcp_in(app, PERSONAL) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool(
                "send_message",
                {"to": "assistant", "message": "x", "context_id": context},
            )
    assert f"Context '{context}' not found for agent 'assistant'" in str(refused.value)
    context = contexts[A2A_ALICE]
    message = {**a2a_message()["message"], "contextId": context}
    answer = await rpc(
        web,
        "SendMessage",
        {"message": message, "configuration": STILL},
        path="/agents/assistant/a2a",
        headers=headers(PERSONAL),
    )
    assert answer.json()["error"] == {
        "code": -32602,
        "message": f"Context '{context}' not found for agent 'assistant'; "
        "omit message.contextId to start a new conversation.",
    }
    assert scripted.sent == ["a", "a"]
    # In work it continues.
    again = await hub.send(
        WORK,
        MCP_ALICE,
        SendRequest(to="assistant", message="b", context_id=contexts[MCP_ALICE]),
    )
    assert again.context_id == contexts[MCP_ALICE]
    for caller in (MCP_ALICE, A2A_ALICE):
        page = await hub.list_tasks(PERSONAL, caller, TaskQuery(agent="assistant"))
        assert page.tasks == []


# Open lists and answers (MAIL-23, MAIL-33).


# The identities of test clients named ``repo/asker`` and ``repo/peer`` (AUTH-3).
ASKER, PEER = "repo/asker@.other", "repo/peer@.other"


async def open_ids(records, tenant: str, caller: str = ASKER) -> list[str]:
    return [r.task_id for r in await records.open_tasks(tenant, caller, PEER)]


async def test_open_lists_and_answers_never_cross(
    app, hub, docket, records, world
) -> None:
    docket.provided["mail"] = await app.resolve(Mail)
    ask = SendRequest(to="repo/peer", message="q")
    opened: dict[str, list[str]] = {WORK: [], PERSONAL: []}
    for tenant in TENANTS:
        first = await hub.send(tenant, ASKER, ask, wait=0)
        opened[tenant].append(first.task_id)
    assert opened[WORK] != opened[PERSONAL]
    # A->B in each tenant is its own open task, and its own timer.
    for tenant in TENANTS:
        assert await open_ids(records, tenant) == opened[tenant]
        assert f"t:{tenant}:expire:{opened[tenant][0]}" in docket.timers
    assert len([k for k in docket.timers if ":expire:" in k]) == 2
    # B's answer to A in personal completes personal's task only.
    answered = await hub.send(
        PERSONAL,
        PEER,
        SendRequest(to="repo/asker", message="a", task_id=opened[PERSONAL][0]),
        wait=0,
    )
    assert answered.task_id == opened[PERSONAL][0]
    assert answered.state == TaskState.COMPLETED
    work_task = await records.get(WORK, opened[WORK][0])
    assert work_task is not None and work_task.state == TaskState.SUBMITTED
    assert await open_ids(records, WORK) == opened[WORK]
    assert await open_ids(records, PERSONAL) == []
    # A second send in work keeps the first open, and leaves personal alone.
    again = await hub.send(WORK, ASKER, ask, wait=0)
    old = await records.get(WORK, opened[WORK][0])
    assert old is not None and old.state == TaskState.SUBMITTED
    assert again.state == TaskState.SUBMITTED
    assert await open_ids(records, WORK) == [opened[WORK][0], again.task_id]
    assert await open_ids(records, PERSONAL) == []
    # Two timers, one a tenant: firing personal's fails its task and work's stays.
    fresh = await hub.send(PERSONAL, ASKER, ask, wait=0)
    key = f"t:{PERSONAL}:expire:{fresh.task_id}"
    expiring = sorted(k for k in docket.timers if ":expire:" in k)
    work_keys = [f"t:{WORK}:expire:{i}" for i in (opened[WORK][0], again.task_id)]
    assert expiring == sorted([key, *work_keys])
    await docket.fire(key)
    ended = await records.get(PERSONAL, fresh.task_id)
    assert ended is not None and ended.state == TaskState.FAILED
    survivor = await records.get(WORK, again.task_id)
    assert survivor is not None and survivor.state == TaskState.SUBMITTED


# Cards (TNT-6).


async def test_a_card_declares_exactly_its_own_tenant(web, world) -> None:
    for tenant in TENANTS:
        card = await web.get(
            "/agents/assistant/.well-known/agent-card.json", headers={TENANT: tenant}
        )
        interfaces = card.json()["supportedInterfaces"]
        assert [i["tenant"] for i in interfaces] == [tenant]
        assert THEIRS[tenant] not in card.text
    plain = await web.get("/agents/assistant/.well-known/agent-card.json")
    assert all("tenant" not in i for i in plain.json()["supportedInterfaces"])


# TNT-8: no door lists tenants.


async def test_there_is_no_route_or_tool_that_lists_tenants(app, web) -> None:
    spec = (Path(__file__).parents[1] / "generated" / "openapi.yaml").read_text()
    paths = re.findall(r"^  (/[^:]*):", spec, flags=re.M)
    assert paths
    assert not [p for p in paths if "tenant" in p.lower()], paths
    async with mcp_in(app, WORK) as client:
        tools = {t.name for t in await client.list_tools()}
    assert not [n for n in tools if "tenant" in n.lower()], tools
    for path in ("/tenants", "/tenants/work", "/admin/tenants"):
        assert (await web.get(path)).status_code in (404, 405)


# Docket jobs run in their tenant (TNT-15).


async def test_a_queued_turn_and_an_expire_timer_run_in_their_tenant(
    app, world, hub, docket, records, scripted
) -> None:
    mail = await app.resolve(Mail)
    docket.provided.update(hub=hub, mail=mail)

    async def run(tenant: str, task_id: str, number: int, key: str) -> None:
        await work.turn(tenant, task_id, number, hub=hub)

    docket._run = run
    scripted.gate = asyncio.Event()
    scripted.results = [completed("done")]
    turn = await hub.send(
        PERSONAL, "alice", SendRequest(to="assistant", message="a"), wait=0
    )
    await until(lambda: scripted.sent)
    key = f"t:{PERSONAL}:turn:{turn.task_id}:1"
    running = await records.get(PERSONAL, turn.task_id)
    assert running is not None and running.state == TaskState.WORKING
    assert running.runner_key == key
    scripted.gate.set()
    await asyncio.gather(*docket.tasks.values())
    stored = await records.get(PERSONAL, turn.task_id)
    assert stored is not None and stored.state == TaskState.COMPLETED
    assert stored.runner_key is None
    for held in ("default", WORK):
        assert await records.get(held, turn.task_id) is None
    # An expire: timer fires in personal, and a same-id work task is untouched.
    asked = SendRequest(to="repo/peer", message="q")
    mine = await hub.send(PERSONAL, "repo/homeonly", asked, wait=0)
    theirs = await hub.send(WORK, "repo/workonly", asked, wait=0)
    await docket.fire(f"t:{PERSONAL}:expire:{mine.task_id}")
    ended = await records.get(PERSONAL, mine.task_id)
    assert ended is not None and ended.state == TaskState.FAILED
    assert (ended.status_message or "").startswith("not read by")
    open_one = await records.get(WORK, theirs.task_id)
    assert open_one is not None and open_one.state == TaskState.SUBMITTED
    for held in ("default", WORK):
        assert await records.get(held, mine.task_id) is None


# A task off the open list is answered in no tenant (MAIL-23).


async def test_a_task_no_longer_open_is_answered_in_no_tenant(
    hub, records, world
) -> None:
    asked = SendRequest(to="repo/peer", message="q")

    async def moved(tenant: str) -> str:
        """A mail task that is no longer submitted or working, but not over."""
        made = await hub.send(tenant, ASKER, asked, wait=0)
        await records.update(
            tenant,
            made.task_id,
            lambda old: old.model_copy(update={"state": TaskState.INPUT_REQUIRED}),
        )
        assert await open_ids(records, tenant) == []
        return made.task_id

    held = {tenant: await moved(tenant) for tenant in (PERSONAL, WORK)}
    answer = SendRequest(to="repo/asker", message="a")
    reply = await hub.send(PERSONAL, PEER, answer, wait=0)
    assert reply.task_id not in held.values()
    assert (reply.tenant, reply.state) == (PERSONAL, TaskState.SUBMITTED)
    for tenant, task_id in held.items():
        kept = await records.get(tenant, task_id)
        assert kept is not None and kept.state == TaskState.INPUT_REQUIRED


# The agent that lists its tenants (TNT-5, CFG-8).


async def test_an_agent_in_one_tenant_is_unknown_at_every_door_in_the_other(
    app, world, web, docket
) -> None:
    async with mcp_in(app, PERSONAL) as client:
        with pytest.raises(ToolError) as nobody:
            await client.call_tool("send_message", {"to": "ghost", "message": "x"})
        with pytest.raises(ToolError) as listed:
            await client.call_tool("send_message", {"to": "wk", "message": "x"})
    assert "wk" not in str(listed.value).split("Available agents", 1)[1]
    # The same refusal a ghost gets, down to the list of agents.
    assert str(nobody.value).replace("ghost", "wk") == str(listed.value)
    for path in ("/agents/wk/a2a",):
        a = await rpc(
            web, "SendMessage", a2a_message(), path=path, headers=headers(PERSONAL)
        )
        b = await rpc(
            web,
            "SendMessage",
            a2a_message(),
            path="/agents/ghost/a2a",
            headers=headers(PERSONAL),
        )
        assert a.status_code == b.status_code == 404 and a.json() == b.json()
    card = await web.get(
        "/agents/wk/.well-known/agent-card.json", headers={TENANT: PERSONAL}
    )
    assert card.status_code == 404
    assert docket.added == []
    # In work it is listed and sendable.
    async with mcp_in(app, WORK) as client:
        rows = json.loads(
            (await client.read_resource("a2a://agents/_index.json"))[0].text
        )
        assert "wk" in {r["uri"].rsplit("/", 1)[1] for r in rows}
        sent = await client.call_tool(
            "send_message", {"to": "wk", "message": "x", "wait_seconds": 0}
        )
    assert sent.structured_content["task_id"]


# The store (TNT-3).


async def test_every_key_is_in_a_tenant_after_a_full_flow(
    app, world, web, store, records, hub
) -> None:
    for door in ("mcp", "a2a"):
        for tenant in TENANTS:
            await send_work(app, web, world, door, tenant)
    await send_work(app, web, world, "mcp", WORK, to="assistant")
    await send_work(app, web, world, "mcp", PERSONAL, to="assistant")
    keys = await keys_of(store)
    assert keys
    stray = [
        k
        for k in keys
        if not k.startswith((f"t:{WORK}:", f"t:{PERSONAL}:", "inbox:t:"))
    ]
    assert stray == []
    assert any(k.startswith(f"t:{WORK}:") for k in keys)
    assert any(k.startswith(f"t:{PERSONAL}:") for k in keys)
    # Remove work's keys (this test's own, by prefix): personal's flow reads on.
    personal_tasks = await tasks_of(records, PERSONAL, MCP_ALICE)
    assert personal_tasks
    for key in [k for k in keys if k.startswith((f"t:{WORK}:", f"inbox:t:{WORK}:"))]:
        await store.delete(key)
    rest = await keys_of(store)
    assert rest and not any(f"t:{WORK}:" in k for k in rest)
    for task in personal_tasks:
        assert (
            await hub.get(PERSONAL, MCP_ALICE, task.task_id)
        ).task_id == task.task_id
    with pytest.raises(TaskNotFound):
        await hub.get(WORK, MCP_ALICE, personal_tasks[0].task_id)


async def test_two_tenants_racing_the_same_name_and_context_never_interleave(
    racy, app, hub, docket, scripted, records
) -> None:
    inboxes = await app.resolve(Inboxes)
    await asyncio.gather(
        *[inboxes.touch(tenant, "repo/same@.other") for tenant in TENANTS]
    )
    ask = SendRequest(to="repo/same", message="q")
    sent = await asyncio.gather(
        *[hub.send(t, "default/alice", ask, wait=0) for t in TENANTS for _ in range(3)]
    )
    for tenant in TENANTS:
        page = await tasks_of(records, tenant)
        assert [t.state for t in page] == [TaskState.SUBMITTED] * 3, tenant
        mine = {s.task_id for s in sent if s.tenant == tenant}
        assert {t.task_id for t in page} == mine
        listed = await records.open_tasks(tenant, "alice", "repo/same@.other")
        assert {r.task_id for r in listed} == mine
