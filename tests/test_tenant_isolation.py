"""Two tenants never cross, on every door (TNT-4, TNT-5, TNT-8, TNT-15, MCP-29).

Two tenants, ``work`` and ``personal``, hold the same names: the configured agent
``assistant``, a member ``repo/peer`` and a caller ``alice``. Each test goes in by
the doors a client has (MCP, ``/agents`` and the member routes, A2A, the CLI) and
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
    Registration,
    SendRequest,
    TaskNotFound,
    TaskQuery,
    TaskState,
)
from kubed.hotline.hub import Hub, Mail, MemberRecords, Members, TaskRecords, work
from kubed.hotline.hub.member_records import box_name
from kubed.hotline.main import create_app
from tests.a2a_client import rpc
from tests.conftest import BACKENDS
from tests.fakes import completed, until, wire
from tests.test_member_cli import Loop, Setup, lines
from tests.test_visibility import over_http

pytestmark = pytest.mark.unit

WORK, PERSONAL = "work", "personal"
TENANTS = (WORK, PERSONAL)
THEIRS = {WORK: PERSONAL, PERSONAL: WORK}
TENANT = "Hotline-Tenant"
AGENT = "Hotline-Agent"
TOKEN = "Hotline-Member-Token"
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
# Each tenant holds ``peer`` (the same name twice) and one member of its own.
MEMBERS = {
    WORK: ["peer", "asker", "workonly"],
    PERSONAL: ["peer", "asker", "homeonly"],
}
NAMES = {
    WORK: {"assistant", "wk", "peer", "asker", "workonly"},
    PERSONAL: {"assistant", "peer", "asker", "homeonly"},
}
ONLY = {WORK: "workonly", PERSONAL: "homeonly"}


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
async def world(app, hub: Hub) -> dict[str, dict[str, Any]]:
    """Each tenant's members, joined: ``world[tenant][name]``."""
    service = await app.resolve(Members)
    return {
        tenant: {
            name: await service.register(
                tenant, Registration(namespace="repo", name=name)
            )
            for name in MEMBERS[tenant]
        }
        for tenant in TENANTS
    }


@pytest.fixture
async def web(app, hub: Hub) -> AsyncIterator[httpx2.AsyncClient]:
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def headers(tenant: str | None, **more: str) -> dict[str, str]:
    return ({TENANT: tenant} if tenant else {}) | {AGENT: "alice"} | more


def mcp_in(app, tenant: str | None, **more: str):
    return over_http(app, headers(tenant, **more))


def a2a_message(text: str = "hi", **more: Any) -> dict[str, Any]:
    message = {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": text}]}
    return {"message": message, **more}


def names_of(rows: list[dict[str, Any]]) -> set[str]:
    return {r["name"] for r in rows}


AGENTS_SEEN = (
    "assistant",
    "wk",
    "repo/peer",
    "repo/asker",
    "repo/same",
    "repo/workonly",
    "repo/homeonly",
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
        # MCP list_agents, a2a://agents, the agents mode's tools, and the cards.
        async with mcp_in(app, tenant) as client:
            got = await client.call_tool("list_agents", {"status": "all"})
            assert names_of(got.structured_content["agents"]) == want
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
        # The A2A and member refusals have fixed texts and list nothing.
        sent = await rpc(
            web,
            "SendMessage",
            a2a_message(),
            path="/agents/repo/ghost/a2a",
            headers={TENANT: tenant},
        )
        assert sent.status_code == 404 and other not in sent.text
        mine = world[tenant]["peer"]
        reply = await web.post(
            f"/members/{mine.member_key}/send",
            json={"to": "repo/ghost", "text": "x"},
            headers={TOKEN: mine.member_token, TENANT: tenant},
        )
        assert reply.json() == {"error": "unknown_agent", "detail": "no such agent"}
    # The other tenant's own member is as unknown as a ghost.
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
        async with mcp_in(app, tenant) as client:
            sent = await client.call_tool(
                "send_message", {"to": to, "message": "hi", "wait_seconds": 0}
            )
        return sent.structured_content["task_id"]
    if door == "a2a":
        answer = await rpc(
            web,
            "SendMessage",
            a2a_message(configuration=STILL),
            path=f"/agents/{to}/a2a",
            headers=headers(tenant),
        )
        return answer.json()["result"]["task"]["id"]
    sender = world[tenant]["workonly" if tenant == WORK else "homeonly"]
    reply = await web.post(
        f"/members/{sender.member_key}/send",
        json={"to": to, "text": "hi"},
        headers={TOKEN: sender.member_token, TENANT: tenant},
    )
    assert reply.status_code == 200, reply.text
    return reply.json()["task_id"]


@pytest.mark.parametrize("sender", TENANTS)
@pytest.mark.parametrize("door", ["mcp", "a2a", "member"])
async def test_a_send_in_one_tenant_never_reaches_the_other(
    app, world, web, store, records, door, sender
) -> None:
    theirs = THEIRS[sender]
    before = await keys_of(store)
    task_id = await send_work(app, web, world, door, sender)
    # The other tenant's member box is empty, and it has no such task, index or key.
    inbox = await app.resolve(Inbox)
    for name in MEMBERS[theirs]:
        member = world[theirs][name]
        assert await inbox.size(box_name(theirs, member.member_key)) == 0
    for caller in ("default/alice", "repo/workonly", "repo/homeonly"):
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
    assert await inbox.size(box_name(sender, peer.member_key)) == 1


# Take and ack (MBR-3, TNT-7).


async def test_a_take_is_in_its_tenant(app, world, web, hub, store) -> None:
    task_id = await send_work(app, web, world, "mcp", WORK)
    inbox = await app.resolve(Inbox)
    peer, there = world[WORK]["peer"], world[PERSONAL]["peer"]
    box = box_name(WORK, peer.member_key)
    refused = {"error": "not_found", "detail": "no such member"}
    # The work member's key and token in personal: no such member; the mail stays.
    take = f"/members/{peer.member_key}/inbox/take"
    for tenant in (PERSONAL, None):
        miss = await web.post(
            take, json={}, headers={TOKEN: peer.member_token, **headers(tenant)}
        )
        assert (miss.status_code, miss.json()) == (404, refused)
    async with mcp_in(
        app,
        PERSONAL,
        **{"Hotline-Member-Key": peer.member_key, TOKEN: peer.member_token},
    ) as client:
        with pytest.raises(ToolError, match="no such member"):
            await client.call_tool("check_inbox", {})
    assert await inbox.size(box) == 1
    # Personal's own member of the same name takes nothing.
    own = await web.post(
        f"/members/{there.member_key}/inbox/take",
        json={},
        headers={TOKEN: there.member_token, TENANT: PERSONAL},
    )
    assert own.status_code == 204
    # In work the route, check_inbox and the ack take and remove it.
    got = await web.post(
        take, json={}, headers={TOKEN: peer.member_token, TENANT: WORK}
    )
    assert got.status_code == 200
    taken = got.json()["messages"]
    assert [m["task_id"] for m in taken] == [task_id]
    wrong = await web.post(
        f"/members/{peer.member_key}/inbox/ack",
        json={"ids": [m["id"] for m in taken]},
        headers={TOKEN: peer.member_token, TENANT: PERSONAL},
    )
    assert (wrong.status_code, wrong.json()) == (404, refused)
    assert await inbox.size(box) == 1
    ok = await web.post(
        f"/members/{peer.member_key}/inbox/ack",
        json={"ids": [m["id"] for m in taken]},
        headers={TOKEN: peer.member_token, TENANT: WORK},
    )
    assert ok.json() == {"acked": 1}
    assert await inbox.size(box) == 0


async def test_check_inbox_takes_in_its_tenant(app, world, web) -> None:
    await send_work(app, web, world, "mcp", WORK)
    peer, there = world[WORK]["peer"], world[PERSONAL]["peer"]
    creds = {"Hotline-Member-Key": peer.member_key, TOKEN: peer.member_token}
    async with mcp_in(app, WORK, **creds) as client:
        got = await client.call_tool("check_inbox", {})
    assert [m["text"] for m in got.structured_content["messages"]] == ["hi"]
    inbox = await app.resolve(Inbox)
    assert await inbox.size(box_name(PERSONAL, there.member_key)) == 0


def cli_env(setup: Setup, joined: dict[str, str], tenant: str | None) -> dict[str, str]:
    return setup.env(
        HOTLINE_MEMBER_KEY=joined["HOTLINE_MEMBER_KEY"],
        HOTLINE_MEMBER_TOKEN=joined["HOTLINE_MEMBER_TOKEN"],
        **({"HOTLINE_TENANT": tenant} if tenant else {}),
    )


@pytest.mark.parametrize("mode", ["http", "store"])
def test_the_cli_is_unreachable_with_another_tenant(
    app, hub, docket, capsys, mode: str
) -> None:
    del hub, docket  # the fakes: no test serves
    loop = Loop()
    try:
        setup = Setup(app, mode, loop)
        joined = {}
        for tenant in TENANTS:
            argv = ["join", "--namespace", "repo", "--name", "peer", "--tenant", tenant]
            assert setup.cli(argv, setup.env()) == 0
            joined[tenant] = lines(capsys.readouterr().out)
        sender = setup.env(
            HOTLINE_MEMBER_KEY=joined[WORK]["HOTLINE_MEMBER_KEY"],
            HOTLINE_MEMBER_TOKEN=joined[WORK]["HOTLINE_MEMBER_TOKEN"],
            HOTLINE_TENANT=WORK,
        )
        # A send in work: only work's peer has mail.
        assert setup.cli(["send", "repo/peer", "hi"], sender) == 0
        capsys.readouterr()
        for verb in (["take"], ["ack", "x"], ["heartbeat"], ["leave"]):
            for tenant in (PERSONAL, None):
                wrong = cli_env(setup, joined[WORK], tenant)
                assert setup.cli(verb, wrong) == 1, (verb, tenant)
                assert "no such member" in capsys.readouterr().err
        # Personal's own peer takes nothing; work's takes its one message.
        assert setup.cli(["take"], cli_env(setup, joined[PERSONAL], PERSONAL)) == 0
        assert capsys.readouterr().out.strip() == ""
        assert setup.cli(["take"], cli_env(setup, joined[WORK], WORK)) == 0
        assert "hi" in capsys.readouterr().out
        # Leaving in the wrong tenant changed nothing: work's peer is still there.
        assert setup.cli(["heartbeat"], cli_env(setup, joined[WORK], WORK)) == 0
    finally:
        loop.close()


# Get, list, cancel and subscribe (MCP-29, A2A-3, A2A-4).


async def test_a_task_cannot_be_read_listed_cancelled_or_subscribed_from_another_tenant(
    app, world, web, records
) -> None:
    task_id = await send_work(app, web, world, "mcp", WORK)
    unknown = UNKNOWN_TASK.format(task_id)
    other = {TENANT: PERSONAL, AGENT: "alice"}
    async with mcp_in(app, PERSONAL) as client:
        for call in (
            client.call_tool("get_task", {"task_id": task_id}),
            client.call_tool("get_task", {"task_id": task_id, "cancel": True}),
        ):
            with pytest.raises(ToolError) as refused:
                await call
            assert unknown in str(refused.value)
        with pytest.raises(Exception, match="not found") as missed:
            await client.read_resource(f"task://{task_id}")
        assert unknown in str(missed.value)
    for method, params in (
        ("GetTask", {"id": task_id}),
        ("CancelTask", {"id": task_id}),
        ("SubscribeToTask", {"id": task_id}),
    ):
        answer = await rpc(web, method, params, path=PEER_A2A, headers=other)
        assert answer.json()["error"] == {"code": -32001, "message": unknown}, method
    listed = await rpc(web, "ListTasks", {}, path=PEER_A2A, headers=other)
    assert listed.json()["result"]["tasks"] == []
    # The task is as it was, and work still has it, through every read.
    stored = await records.get(WORK, task_id)
    assert stored is not None and stored.state == TaskState.SUBMITTED
    assert stored.status_message is None
    mine = {TENANT: WORK, AGENT: "alice"}
    seen = await rpc(web, "ListTasks", {}, path=PEER_A2A, headers=mine)
    assert [t["id"] for t in seen.json()["result"]["tasks"]] == [task_id]
    async with mcp_in(app, WORK) as client:
        got = await client.call_tool("get_task", {"task_id": task_id})
        assert got.structured_content["state"] == "submitted"
        assert task_id in (await client.read_resource(f"task://{task_id}"))[0].text


# Contexts (MCP-29, A2A-9).


async def test_a_context_id_is_not_portable_across_tenants(
    app, world, web, hub, docket, scripted
) -> None:
    wire(docket, hub)
    scripted.results = [completed("w"), completed("again")]
    done = await hub.send(WORK, "alice", SendRequest(to="assistant", message="a"))
    assert done.state == TaskState.COMPLETED
    context = done.context_id
    # The id in personal is no context there: the unknown-context text, over MCP,
    # A2A and the member route.
    async with mcp_in(app, PERSONAL) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool(
                "send_message",
                {"to": "assistant", "message": "x", "context_id": context},
            )
    assert f"Context '{context}' not found for agent 'assistant'" in str(refused.value)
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
    sender = world[PERSONAL]["homeonly"]
    reply = await web.post(
        f"/members/{sender.member_key}/send",
        json={"to": "assistant", "text": "x", "context_id": context},
        headers={TOKEN: sender.member_token, TENANT: PERSONAL},
    )
    assert (reply.status_code, reply.json()["error"]) == (404, "context_not_found")
    assert scripted.sent == ["a"]
    # In work it continues.
    again = await hub.send(
        WORK, "alice", SendRequest(to="assistant", message="b", context_id=context)
    )
    assert again.context_id == context
    page = await hub.list_tasks(PERSONAL, "alice", TaskQuery(agent="assistant"))
    assert page.tasks == []


# Pair, supersede and answer (MAIL-3, MAIL-4, MAIL-5).


async def test_pair_supersede_and_answer_never_cross(
    app, hub, docket, records, world
) -> None:
    docket.provided["mail"] = await app.resolve(Mail)
    ask = SendRequest(to="repo/peer", message="q")
    opened: dict[str, list[str]] = {WORK: [], PERSONAL: []}
    for tenant in TENANTS:
        first = await hub.send(tenant, "repo/asker", ask, wait=0)
        opened[tenant].append(first.task_id)
    assert opened[WORK] != opened[PERSONAL]
    # A->B in each tenant is its own open task, and its own timer.
    for tenant in TENANTS:
        assert (
            await records.pair(tenant, "repo/asker", "repo/peer") == (opened[tenant][0])
        )
        assert f"t:{tenant}:expire:{opened[tenant][0]}" in docket.timers
    assert len([k for k in docket.timers if ":expire:" in k]) == 2
    # B's send to A in personal completes personal's task only.
    answered = await hub.send(
        PERSONAL, "repo/peer", SendRequest(to="repo/asker", message="a"), wait=0
    )
    assert answered.task_id == opened[PERSONAL][0]
    assert answered.state == TaskState.COMPLETED
    work_task = await records.get(WORK, opened[WORK][0])
    assert work_task is not None and work_task.state == TaskState.SUBMITTED
    assert await records.pair(WORK, "repo/asker", "repo/peer") == opened[WORK][0]
    # A supersede in work leaves personal alone.
    again = await hub.send(WORK, "repo/asker", ask, wait=0)
    old = await records.get(WORK, opened[WORK][0])
    assert old is not None and old.state == TaskState.CANCELLED
    assert again.state == TaskState.SUBMITTED
    # Two timers, one a tenant: firing personal's fails its task and work's stays.
    fresh = await hub.send(PERSONAL, "repo/asker", ask, wait=0)
    key = f"t:{PERSONAL}:expire:{fresh.task_id}"
    expiring = sorted(k for k in docket.timers if ":expire:" in k)
    assert expiring == sorted([key, f"t:{WORK}:expire:{again.task_id}"])
    await docket.fire(key)
    ended = await records.get(PERSONAL, fresh.task_id)
    assert ended is not None and ended.state == TaskState.FAILED
    survivor = await records.get(WORK, again.task_id)
    assert survivor is not None and survivor.state == TaskState.SUBMITTED


# Members and cards (TNT-6, TNT-7).


async def test_a_member_is_unreachable_with_another_tenant(app, world, web) -> None:
    peer = world[WORK]["peer"]
    refused = {"error": "not_found", "detail": "no such member"}
    base = f"/members/{peer.member_key}"
    calls = (
        ("POST", f"{base}/heartbeat", {}),
        ("POST", f"{base}/inbox/take", {}),
        ("POST", f"{base}/inbox/ack", {"ids": ["x"]}),
        ("POST", f"{base}/send", {"to": "assistant", "text": "x"}),
        ("DELETE", base, None),
    )
    members = await app.resolve(MemberRecords)
    for tenant in (PERSONAL, None):
        for method, path, body in calls:
            miss = await web.request(
                method,
                path,
                json=body,
                headers={TOKEN: peer.member_token, **headers(tenant)},
            )
            assert (miss.status_code, miss.json()) == (404, refused), (method, path)
    async with mcp_in(
        app,
        PERSONAL,
        **{"Hotline-Member-Key": peer.member_key, TOKEN: peer.member_token},
    ) as client:
        with pytest.raises(ToolError, match="no such member"):
            await client.call_tool("check_inbox", {})
    # Nothing changed: the member is still there, and still work's.
    still = await members.get(WORK, peer.member_key)
    assert still is not None and still.tenant == WORK
    assert await members.get(PERSONAL, peer.member_key) is None
    ok = await web.post(
        f"{base}/heartbeat", json={}, headers={TOKEN: peer.member_token, TENANT: WORK}
    )
    assert ok.status_code == 204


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
    assert (ended.status_message or "").startswith("no answer")
    open_one = await records.get(WORK, theirs.task_id)
    assert open_one is not None and open_one.state == TaskState.SUBMITTED
    for held in ("default", WORK):
        assert await records.get(held, mine.task_id) is None


# A stale pair is released in its tenant (MAIL-4).


async def test_a_stale_pair_is_released_in_its_own_tenant(
    hub, records, world, monkeypatch
) -> None:
    asked = SendRequest(to="repo/peer", message="q")

    async def stale(tenant: str, caller: str = "repo/asker") -> str:
        """A pair that names a task that is no longer an unanswered mail task. It is
        not over, so nothing but the hub's own release clears the pair."""
        made = await hub.send(tenant, caller, asked, wait=0)
        moved = await records.update(
            tenant,
            made.task_id,
            lambda old: old.model_copy(update={"state": TaskState.INPUT_REQUIRED}),
        )
        assert moved is not None
        assert await records.pair(tenant, caller, "repo/peer") == made.task_id
        return made.task_id

    held = {tenant: await stale(tenant) for tenant in (PERSONAL, WORK)}
    released: list[str] = []
    real = TaskRecords.release_pair

    async def spy(self: TaskRecords, tenant: str, *args: Any) -> None:
        released.append(tenant)
        await real(self, tenant, *args)

    monkeypatch.setattr(TaskRecords, "release_pair", spy)
    # An answer finds the pair stale and releases it, in personal only.
    answer = SendRequest(to="repo/asker", message="a")
    await hub.send(PERSONAL, "repo/peer", answer, wait=0)
    assert await records.pair(PERSONAL, "repo/asker", "repo/peer") is None
    assert await records.pair(WORK, "repo/asker", "repo/peer") == held[WORK]
    assert released and set(released) == {PERSONAL}
    # A new send over a stale pair ends it as superseded, and releases it, in its own
    # tenant too: work's is as it was.
    released.clear()
    again = await stale(PERSONAL, "alice")
    released.clear()
    await hub.send(PERSONAL, "alice", asked, wait=0)
    assert released and set(released) == {PERSONAL}
    superseded = await records.get(PERSONAL, again)
    assert superseded is not None and superseded.state == TaskState.INPUT_REQUIRED
    assert await records.pair(WORK, "repo/asker", "repo/peer") == held[WORK]
    work_task = await records.get(WORK, held[WORK])
    assert work_task is not None and work_task.state == TaskState.INPUT_REQUIRED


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
    sender = world[PERSONAL]["homeonly"]
    reply = await web.post(
        f"/members/{sender.member_key}/send",
        json={"to": "wk", "text": "x"},
        headers={TOKEN: sender.member_token, TENANT: PERSONAL},
    )
    assert reply.json() == {"error": "unknown_agent", "detail": "no such agent"}
    assert docket.added == []
    # In work it is listed and sendable.
    async with mcp_in(app, WORK) as client:
        rows = (
            await client.call_tool("list_agents", {"status": "all"})
        ).structured_content
        assert "wk" in names_of(rows["agents"])
        sent = await client.call_tool(
            "send_message", {"to": "wk", "message": "x", "wait_seconds": 0}
        )
    assert sent.structured_content["task_id"]


# The store (TNT-3).


async def test_every_key_is_in_a_tenant_after_a_full_flow(
    app, world, web, store, records, hub
) -> None:
    for door in ("mcp", "a2a", "member"):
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
    personal_tasks = await tasks_of(records, PERSONAL)
    assert personal_tasks
    for key in [k for k in keys if k.startswith((f"t:{WORK}:", f"inbox:t:{WORK}:"))]:
        await store.delete(key)
    rest = await keys_of(store)
    assert rest and not any(f"t:{WORK}:" in k for k in rest)
    for task in personal_tasks:
        assert (
            await hub.get(PERSONAL, "default/alice", task.task_id)
        ).task_id == task.task_id
    with pytest.raises(TaskNotFound):
        await hub.get(WORK, "default/alice", personal_tasks[0].task_id)


async def test_two_tenants_racing_the_same_name_and_context_never_interleave(
    racy, app, hub, docket, scripted, records
) -> None:
    service = await app.resolve(Members)
    joined = await asyncio.gather(
        *[
            service.register(tenant, Registration(namespace="repo", name="same"))
            for tenant in TENANTS
        ]
    )
    assert joined[0].member_key != joined[1].member_key
    ask = SendRequest(to="repo/same", message="q")
    sent = await asyncio.gather(
        *[hub.send(t, "default/alice", ask, wait=0) for t in TENANTS for _ in range(3)]
    )
    for tenant in TENANTS:
        page = await tasks_of(records, tenant)
        open_ones = [t for t in page if t.state == TaskState.SUBMITTED]
        assert len(open_ones) == 1, tenant
        mine = {s.task_id for s in sent if s.tenant == tenant}
        assert {t.task_id for t in page} == mine
        assert await records.pair(tenant, "alice", "repo/same") == open_ones[0].task_id
