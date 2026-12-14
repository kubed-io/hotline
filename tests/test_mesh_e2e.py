"""Two tenants and the mesh end to end (#62): the real composition, its lifespan and
Docket worker, and the real ``openai_responses`` backend speaking to ``OpenAIMock``.

``work`` and ``personal`` hold the same names (the configured agents, a member
``repo/peer``) and never see each other's directory, mail or tasks on MCP, HTTP and
A2A (TNT-4, MCP-29, A2A-7, A2A-8). An A2A client copies its card's ``tenant`` onto
every request (TNT-10, A2A-5). Inside a tenant the mesh is a glob that follows a
renamed member (MCP-23), a ``label:`` group whose members reach each other (TNT-12),
and an accept list that refuses an outsider as it refuses a ghost but lets an answer
through (TNT-13, TNT-14, MCP-30). The module takes ``engine``, so it runs on the
memory engine and, with a Redis at hand, on Redis too."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx2
import pytest
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.types import GetTaskRequest
from a2a.types import TaskState as A2AState
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import QuickMCP, ToolError

from kubed.hotline.domain import TaskNotFound, TaskState
from kubed.hotline.main import create_app
from tests.a2a_client import rpc
from tests.a2a_sdk import a2a_client, a2a_send
from tests.fakes import agent_tools
from tests.mock_backends import OpenAIMock
from tests.served import BASE, ENDS, Served, config, serving, stored

pytestmark = pytest.mark.unit

WORK, PERSONAL = "work", "personal"
TENANTS = (WORK, PERSONAL)
TENANT = "Hotline-Tenant"
AGENT = "Hotline-Agent"
KEY = "Hotline-Member-Key"
TOKEN = "Hotline-Member-Token"
TOOLS = "Hotline-Tools"
SELECT = "Hotline-Agents"
CONFIGURED = {"assistant", "deployer", "worker", "streamer"}
GHOST_TEXT = {"error": "unknown_agent", "detail": "no such agent"}
NO_AGENT = {"error": "not_found", "detail": "No such agent."}
PARTY = "label:team=party"


def build(engine: dict[str, Any]) -> QuickMCP:
    return create_app({**config(engine), "members": {}})


async def join(
    served: Served,
    tenant: str,
    address: str,
    *,
    labels: dict[str, str] | None = None,
    accepts: str | None = None,
) -> dict[str, str]:
    """Joins ``address`` in ``tenant`` over HTTP: its key, token and tenant, as the
    headers a member's MCP connection and routes send."""
    namespace, name = address.split("/")
    body: dict[str, Any] = {"namespace": namespace, "name": name}
    if labels:
        body["labels"] = labels
    if accepts is not None:
        body["accepts"] = accepts
    reply = await served.http.post(
        "/members/register", json=body, headers={TENANT: tenant}
    )
    assert reply.status_code == 200, reply.text
    joined = reply.json()
    assert joined["address"] == address
    return {KEY: joined["member_key"], TOKEN: joined["member_token"], TENANT: tenant}


async def take(served: Served, member: dict[str, str], wait: int = 1) -> list[Any]:
    """The member's mail, taken over HTTP: ``[]`` when its box stays empty."""
    reply = await served.http.post(
        f"/members/{member[KEY]}/inbox/take",
        json={"wait": wait},
        headers={TOKEN: member[TOKEN], TENANT: member[TENANT]},
    )
    if reply.status_code == 204:
        return []
    assert reply.status_code == 200, reply.text
    return list(reply.json()["messages"])


async def route_send(
    served: Served, member: dict[str, str], to: str, text: str
) -> httpx2.Response:
    """A send as ``member`` through the members route."""
    return await served.http.post(
        f"/members/{member[KEY]}/send",
        json={"to": to, "text": text},
        headers={TOKEN: member[TOKEN], TENANT: member[TENANT]},
    )


async def a2a_post(
    served: Served, address: str, tenant: str, text: str, caller: str | None = None
) -> httpx2.Response:
    """A JSON-RPC ``SendMessage`` to ``address`` whose ``params.tenant`` is
    ``tenant``, as an A2A client that read the tenant's card sends it."""
    params = {
        "tenant": tenant,
        "message": {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": text}]},
        "configuration": {"returnImmediately": True},
    }
    headers = {AGENT: caller} if caller else {}
    return await rpc(
        served.http,
        "SendMessage",
        params,
        path=f"/agents/{address}/a2a",
        headers=headers,
    )


def sent(to: str, text: str) -> dict[str, Any]:
    return {"to": to, "message": text, "wait_seconds": 0}


async def refusal(served: Served, headers: dict[str, str], tool: str, args: Any) -> str:
    async with served.mcp(headers, mode="legacy") as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool(tool, args)
    return str(refused.value)


def labels_on(card: dict[str, Any]) -> list[dict[str, str]]:
    """The labels a member's card carries in its Mail extension's params."""
    return [
        e["params"]["labels"]
        for e in card["capabilities"].get("extensions", [])
        if "labels" in (e.get("params") or {})
    ]


# The boundary (TNT-4, MCP-29, A2A-7).


async def test_two_tenants_share_names_and_never_see_each_others_directory(
    engine,
) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            peers = {
                t: await join(served, t, "repo/peer", labels={"home": t})
                for t in TENANTS
            }
            seen: dict[str, dict[str, Any]] = {}
            for tenant in TENANTS:
                headers = {TENANT: tenant, AGENT: "alice"}
                async with served.mcp(headers, mode="legacy") as client:
                    listed = await client.read_resource("a2a://agents/_index.json")
                    resource = await client.read_resource("a2a://agents/repo/peer")
                over_http = await served.http.get(
                    "/agents", params={"status": "all"}, headers={TENANT: tenant}
                )
                card = await served.http.get(
                    "/agents/repo/peer/.well-known/agent-card.json",
                    headers={TENANT: tenant},
                )
                seen[tenant] = {
                    "mcp": json.loads(listed[0].text),
                    "a2a://": json.loads(resource[0].text),
                    "http": over_http.json()["agents"],
                    "card": card.json(),
                }
    assert peers[WORK][KEY] != peers[PERSONAL][KEY]
    for tenant in TENANTS:
        rows = seen[tenant]["http"]
        assert {r["name"] for r in rows} == CONFIGURED | {"peer"}
        [peer] = [r for r in rows if r["name"] == "peer"]
        assert (peer["namespace"], peer["labels"]) == ("repo", {"home": tenant})
        # a2a://agents' rows: named by the address, the labels in _meta.
        rows = seen[tenant]["mcp"]
        assert {r["uri"].rsplit("/", 1)[1] for r in rows} == CONFIGURED | {"peer"}
        [peer] = [r for r in rows if r["name"] == "repo/peer"]
        assert peer["_meta"]["io.kubed.hotline/labels"] == {"home": tenant}
        for door in ("card", "a2a://"):
            card = seen[tenant][door]
            assert [i["tenant"] for i in card["supportedInterfaces"]] == [tenant]
            assert labels_on(card) == [{"home": tenant}], door


async def test_mail_sent_in_a_tenant_reaches_only_its_own_member(engine) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            peers = {t: await join(served, t, "repo/peer") for t in TENANTS}
            askers = {t: await join(served, t, "repo/asker") for t in TENANTS}
            for tenant in TENANTS:
                headers = {TENANT: tenant, AGENT: "alice"}
                async with served.mcp(headers, mode="legacy") as client:
                    over_mcp = await client.call_tool(
                        "send_message", sent("repo/peer", f"mcp {tenant}")
                    )
                assert over_mcp.structured_content["state"] == "submitted"
                over_http = await route_send(
                    served, askers[tenant], "repo/peer", f"http {tenant}"
                )
                assert over_http.status_code == 200, over_http.text
                over_a2a = await a2a_post(served, "repo/peer", tenant, f"a2a {tenant}")
                assert over_a2a.status_code == 200, over_a2a.text
            mail = {t: await take(served, peers[t]) for t in TENANTS}
            # The takes emptied both boxes: nothing more arrives from the other.
            again = {t: await take(served, peers[t], 0) for t in TENANTS}
    for tenant in TENANTS:
        assert sorted((m["from"], m["text"]) for m in mail[tenant]) == [
            ("a2a", f"a2a {tenant}"),
            ("alice", f"mcp {tenant}"),
            ("repo/asker", f"http {tenant}"),
        ]
    assert again == {WORK: [], PERSONAL: []}


async def test_a_task_in_a_tenant_is_unknown_in_the_other(engine) -> None:
    app = build(engine)
    mock = OpenAIMock()
    async with serving(app, mock) as served:
        async with asyncio.timeout(ENDS):
            alice = {TENANT: WORK, AGENT: "alice"}
            # MCP's task path runs the turn on the worker.
            async with served.mcp(alice) as client:
                running = await call_tool_task(
                    client, "send_message", {"to": "assistant", "message": "one"}
                )
                over_mcp = (await running.result()).structured_content
            _, work_a2a = await a2a_client(served.http, "assistant", tenant=WORK)
            over_a2a = await a2a_send(work_a2a, "two")
            # The same caller, the same agent, in personal.
            texts: dict[str, list[str]] = {}
            for task_id in (over_mcp["task_id"], "tsk_" + "0" * 32):
                theirs = {TENANT: PERSONAL, AGENT: "alice"}
                async with served.mcp(theirs, mode="legacy") as client:
                    with pytest.raises(ToolError) as cancelled:
                        await client.call_tool("cancel_task", {"task_id": task_id})
                    with pytest.raises(Exception) as read:
                        await client.read_resource(f"a2a://tasks/{task_id}")
                texts.setdefault("cancel", []).append(
                    str(cancelled.value).replace(task_id, "<id>")
                )
                texts.setdefault("a2a://tasks/", []).append(
                    str(read.value).replace(task_id, "<id>")
                )
            replies = []
            for task_id in (over_a2a.id, "tsk_" + "1" * 32):
                reply = await rpc(
                    served.http,
                    "GetTask",
                    {"id": task_id, "tenant": PERSONAL},
                    path="/agents/default/assistant/a2a",
                )
                replies.append((reply.status_code, reply.json()["error"]["code"]))
            _, personal_a2a = await a2a_client(
                served.http, "assistant", tenant=PERSONAL
            )
            with pytest.raises(Exception) as sdk:
                await personal_a2a.get_task(
                    GetTaskRequest(id=over_a2a.id, tenant=PERSONAL)
                )
            mine = await work_a2a.get_task(GetTaskRequest(id=over_a2a.id, tenant=WORK))
            for task_id, caller in (
                (over_mcp["task_id"], "default/alice"),
                (over_a2a.id, "default/a2a"),
            ):
                assert (await stored(app, task_id, caller, tenant=WORK)).tenant == WORK
                with pytest.raises(TaskNotFound):
                    await stored(app, task_id, caller, tenant=PERSONAL)
    assert (over_mcp["state"], over_mcp["message"]) == ("completed", "turn 1")
    assert over_a2a.status.state == A2AState.TASK_STATE_COMPLETED
    assert mine.status.state == A2AState.TASK_STATE_COMPLETED
    for door, (theirs, ghost) in texts.items():
        assert theirs == ghost, door
    assert replies[0] == replies[1]
    assert replies[0][1] == -32001
    assert "not found" in str(sdk.value).lower()


# The A2A tenant echo (TNT-10, A2A-5, A2A-8).


async def test_an_a2a_client_echoes_its_cards_tenant(engine) -> None:
    app = build(engine)
    sends: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    async def record(request: httpx2.Request) -> None:
        if request.method == "POST" and request.url.path.endswith("/a2a"):
            body = json.loads(await request.aread())
            sends.append((request.url.path, dict(request.headers), body))

    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            peer = await join(served, WORK, "repo/peer")
            served.http.event_hooks["request"].append(record)
            tasks = {}
            cards = {}
            for tenant in (WORK, None):
                cards[tenant], client = await a2a_client(
                    served.http, "assistant", tenant=tenant
                )
                tasks[tenant] = await a2a_send(client, f"hi {tenant}")
            # A member's card, read in work, sends to it in work.
            card = await A2ACardResolver(
                served.http, f"{BASE}/agents/repo/peer"
            ).get_agent_card(http_kwargs={"headers": {TENANT: WORK}})
            client = ClientFactory(
                ClientConfig(httpx_client=served.http, streaming=False, polling=True)
            ).create(card)
            mailed = await a2a_send(client, "to the peer")
            [mail] = await take(served, peer)
            work = await stored(app, tasks[WORK].id, "default/a2a", tenant=WORK)
            default = await stored(app, tasks[None].id, "default/a2a")
            with pytest.raises(TaskNotFound):
                await stored(app, tasks[WORK].id, "default/a2a")
    assert [i.tenant for i in cards[WORK].supported_interfaces] == [WORK]
    assert [i.tenant for i in cards[None].supported_interfaces] == [""]
    assert [i.tenant for i in card.supported_interfaces] == [WORK]
    assert [path for path, _, _ in sends] == [
        "/agents/default/assistant/a2a",
        "/agents/default/assistant/a2a",
        "/agents/repo/peer/a2a",
    ]
    # The tenant rides in the body only: no send carries Hotline-Tenant.
    assert [body["params"].get("tenant") for _, _, body in sends] == [
        WORK,
        None,
        WORK,
    ]
    assert not any(TENANT.lower() in headers for _, headers, _ in sends)
    assert (work.tenant, work.state) == (WORK, TaskState.COMPLETED)
    assert (default.tenant, default.state) == ("default", TaskState.COMPLETED)
    assert (mail["text"], mail["task_id"]) == ("to the peer", mailed.id)


# The mesh (MCP-23, TNT-12 to TNT-14, MCP-30).


async def test_a_glob_selection_follows_a_renamed_member(engine) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):

            async def session(alias: str) -> dict[str, str]:
                reply = await served.http.post(
                    "/members/register",
                    json={
                        "namespace": "cluster",
                        "member_id": "claude:s-1",
                        "harness": "claude",
                        "alias": alias,
                    },
                    headers={TENANT: WORK},
                )
                assert reply.status_code == 200, reply.text
                joined = reply.json()
                return {
                    KEY: joined["member_key"],
                    TOKEN: joined["member_token"],
                    TENANT: WORK,
                }

            glob = {TENANT: WORK, AGENT: "ops/watcher", SELECT: "*/cluster-*"}
            tools = {**glob, TOOLS: "agents"}

            async def view() -> tuple[list[str], list[str]]:
                async with served.mcp(tools, mode="legacy") as client:
                    named = [t.name for t in agent_tools(await client.list_tools())]
                listed = await served.http.get(
                    "/agents", params={"agents": "*/cluster-*"}, headers={TENANT: WORK}
                )
                return named, [a["name"] for a in listed.json()["agents"]]

            before = await session("cluster-15")
            seen_before = await view()
            async with served.mcp(tools, mode="legacy") as client:
                first = await client.call_tool(
                    "cluster-15", {"message": "before", "wait_seconds": 0}
                )
            after = await session("cluster-16")
            seen_after = await view()
            # MCP's task path: the worker rebuilds the selection from the carry.
            async with served.mcp(tools) as client:
                running = await call_tool_task(
                    client, "cluster-16", {"message": "after", "wait_seconds": 0}
                )
                second = (await running.result()).structured_content
            stale = await refusal(served, tools, "cluster-15", {"message": "hi"})
            mail = await take(served, after)
            # The personal tenant's same glob selects nothing.
            async with served.mcp({**tools, TENANT: PERSONAL}, mode="legacy") as client:
                elsewhere = [t.name for t in agent_tools(await client.list_tools())]
    assert before[KEY] == after[KEY]
    # A client without tasks is listed cancel_task too (MCP-4).
    assert seen_before == (["cluster-15", "cancel_task"], ["cluster-15"])
    assert seen_after == (["cluster-16", "cancel_task"], ["cluster-16"])
    assert first.structured_content["agent"] == "cluster/cluster-15"
    assert second["agent"] == "cluster/cluster-16"
    assert stale.startswith("Unknown agent 'cluster-15'")
    assert "cluster/cluster-16" in stale
    # Mail sent before the rename and after it is in the one box.
    assert [(m["from"], m["text"]) for m in mail] == [
        ("ops/watcher", "before"),
        ("ops/watcher", "after"),
    ]
    assert elsewhere == ["cancel_task"]


async def test_a_label_group_reaches_each_other(engine) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            party = {
                address: await join(
                    served, WORK, address, labels={"team": "party"}, accepts=PARTY
                )
                for address in ("ops/a", "cluster/b", "actions/c")
            }
            outsider = await join(served, WORK, "ops/d")

            def in_party(member: dict[str, str]) -> dict[str, str]:
                return {**member, TOOLS: "agents", SELECT: PARTY}

            async with served.mcp(in_party(party["ops/a"]), mode="legacy") as client:
                a_sees = sorted(t.name for t in agent_tools(await client.list_tools()))
                a_to_b = await client.call_tool(
                    "b", {"message": "a to b", "wait_seconds": 0}
                )
            b_to_c = await route_send(served, party["cluster/b"], "actions/c", "b to c")
            # c's send runs on the worker (MCP's task path).
            async with served.mcp(in_party(party["actions/c"])) as client:
                running = await call_tool_task(
                    client, "a", {"message": "c to a", "wait_seconds": 0}
                )
                c_to_a = (await running.result()).structured_content
            mail = {a: await take(served, m) for a, m in party.items()}
            # The outsider still sees the group (discovery is the selection's), and
            # its send reads as a send to a ghost.
            async with served.mcp(in_party(outsider), mode="legacy") as client:
                d_sees = sorted(t.name for t in agent_tools(await client.list_tools()))
            refused = await refusal(served, in_party(outsider), "a", {"message": "x"})
            ghost = await refusal(served, in_party(outsider), "z", {"message": "x"})
    # Each sees itself too.
    assert a_sees == ["a", "b", "c", "cancel_task"]
    assert d_sees == a_sees
    assert a_to_b.structured_content["agent"] == "cluster/b"
    assert b_to_c.status_code == 200, b_to_c.text
    assert c_to_a["agent"] == "ops/a"
    assert {a: [(m["from"], m["text"]) for m in got] for a, got in mail.items()} == {
        "ops/a": [("actions/c", "c to a")],
        "cluster/b": [("ops/a", "a to b")],
        "actions/c": [("cluster/b", "b to c")],
    }
    # The agents mode names the tool's agent by its address, as for a stale tool;
    # the list of agents the outsider may reach is empty: the group refuses it.
    assert refused.replace("'ops/a'", "'z'") == ghost
    assert "selection: none." in refused


async def test_an_accept_list_refuses_an_outsider_but_passes_an_answer(engine) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            # In work ops/x takes only the cluster; in personal it takes anyone.
            x = {
                WORK: await join(served, WORK, "ops/x", accepts="*/cluster-*"),
                PERSONAL: await join(served, PERSONAL, "ops/x"),
            }
            y = {t: await join(served, t, "ops/y") for t in TENANTS}
            # The outsider, through every door, reads what a ghost reads.
            texts = []
            for to in ("ops/x", "ops/ghost"):
                over_mcp = await refusal(served, y[WORK], "send_message", sent(to, "x"))
                over_http = await route_send(served, y[WORK], to, "x")
                over_a2a = await a2a_post(served, to, WORK, "x", caller="ops/y")
                texts.append(
                    (
                        over_mcp.replace(f"'{to}'", "'<to>'"),
                        (over_http.status_code, over_http.json()),
                        (over_a2a.status_code, over_a2a.json()),
                    )
                )
            # The same send in personal lands, and a cluster session lands in work.
            elsewhere = await route_send(served, y[PERSONAL], "ops/x", "hi")
            insider = await a2a_post(
                served, "ops/x", WORK, "hi", caller="cluster/cluster-15"
            )
            # ops/x asks ops/y twice; ops/y answers once by MCP, once by A2A.
            answers = []
            for door in ("mcp", "a2a"):
                asked = await route_send(served, x[WORK], "ops/y", f"ask {door}")
                assert asked.status_code == 200, asked.text
                [question] = await take(served, y[WORK])
                if door == "mcp":
                    async with served.mcp(y[WORK], mode="legacy") as client:
                        done = await client.call_tool(
                            "send_message", sent(question["from"], "answer")
                        )
                    answers.append(
                        (asked.json()["task_id"], done.structured_content["task_id"])
                    )
                else:
                    reply = await a2a_post(
                        served, question["from"], WORK, "answer", caller="ops/y"
                    )
                    assert reply.status_code == 200, reply.text
                    answers.append(
                        (asked.json()["task_id"], reply.json()["result"]["task"]["id"])
                    )
                ended = await stored(app, asked.json()["task_id"], "ops/x", tenant=WORK)
                assert ended.state == TaskState.COMPLETED, door
            x_mail = await take(served, x[WORK])
    refused, ghost = texts
    assert refused == ghost
    assert refused[0].startswith("Unknown agent '<to>'")
    assert refused[1] == (404, GHOST_TEXT)
    assert refused[2] == (404, NO_AGENT)
    assert elsewhere.status_code == 200, elsewhere.text
    assert insider.status_code == 200, insider.text
    assert insider.json()["result"]["task"]["status"]["state"] == (
        "TASK_STATE_SUBMITTED"
    )
    assert [asked == landed for asked, landed in answers] == [True, True]
    # Only the insider's message is in ops/x's box: the outsider's never arrived.
    assert [(m["from"], m["text"]) for m in x_mail if "state" not in m] == [
        ("cluster/cluster-15", "hi")
    ]
    # Beside it, the notices of ops/x's own answered tasks (MAIL-22).
    assert [(m["from"], m["state"]) for m in x_mail if "state" in m] == [
        ("ops/y", "completed"),
        ("ops/y", "completed"),
    ]
