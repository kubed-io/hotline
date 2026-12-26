"""Two tenants and the mesh end to end (#62): the real composition, its lifespan and
Docket worker, and the real ``openai_responses`` backend speaking to ``OpenAIMock``.

``work`` and ``personal`` hold the same names (the configured agents, a member
``repo/peer``) and never see each other's directory, mail or tasks on MCP, HTTP and
A2A (TNT-4, MCP-29, A2A-7, A2A-8). An A2A client copies its card's ``tenant`` onto
every request (TNT-10, A2A-5). The module takes ``engine``, so it runs on the memory
engine and, with a Redis at hand, on Redis too."""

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
from kubed.hotline.hub import Mail
from kubed.hotline.main import create_app
from tests import member_setup
from tests.a2a_client import rpc
from tests.a2a_sdk import a2a_client, a2a_send
from tests.mock_backends import OpenAIMock
from tests.served import BASE, ENDS, Served, config, serving, stored

pytestmark = pytest.mark.unit

WORK, PERSONAL = "work", "personal"
TENANTS = (WORK, PERSONAL)
TENANT = "Hotline-Tenant"
AGENT = "Hotline-Agent"
KEY = "Hotline-Member-Key"
TOKEN = "Hotline-Member-Token"
CONFIGURED = {"assistant", "deployer", "worker", "streamer"}


def build(engine: dict[str, Any]) -> QuickMCP:
    return create_app({**config(engine), "members": {}})


def held(member: dict[str, str]) -> dict[str, str]:
    """``member`` (its headers) as the joined dict ``member_setup`` takes."""
    return {"member_key": member[KEY], "member_token": member[TOKEN]}


async def join(
    served: Served,
    tenant: str,
    address: str,
    *,
    title: str = "",
    accepts: str | None = None,
) -> dict[str, str]:
    """Joins ``address`` in ``tenant``: its key, token and tenant, as the headers a
    member's MCP connection sends."""
    namespace, name = address.split("/")
    joined = await member_setup.join(
        served.app, namespace, name, tenant=tenant, title=title, accepts=accepts
    )
    assert joined["address"] == address
    return {KEY: joined["member_key"], TOKEN: joined["member_token"], TENANT: tenant}


async def take(served: Served, member: dict[str, str]) -> list[Any]:
    """The member's mail, once it has some."""
    return await member_setup.take(served.app, held(member), tenant=member[TENANT])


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


# The boundary (TNT-4, MCP-29, A2A-7).


async def test_two_tenants_share_names_and_never_see_each_others_directory(
    engine,
) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            peers = {
                t: await join(served, t, "repo/peer", title=f"{t} peer")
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
    # Each tenant's inboxes: the member's and the caller's (MAIL-23).
    names = CONFIGURED | {"peer", "alice"}
    for tenant in TENANTS:
        rows = seen[tenant]["http"]
        assert {r["name"] for r in rows} == names
        [peer] = [r for r in rows if r["name"] == "peer"]
        assert (peer["namespace"], peer["kind"]) == ("repo", "inbox")
        # a2a://agents' rows: named by the address.
        rows = seen[tenant]["mcp"]
        assert {r["uri"].rsplit("/", 1)[1] for r in rows} == names
        for door in ("card", "a2a://"):
            card = seen[tenant][door]
            assert [i["tenant"] for i in card["supportedInterfaces"]] == [tenant]
            assert card["name"] == "peer", door


async def test_mail_sent_in_a_tenant_reaches_only_its_own_member(engine) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            peers = {t: await join(served, t, "repo/peer") for t in TENANTS}
            for tenant in TENANTS:
                headers = {TENANT: tenant, AGENT: "alice"}
                async with served.mcp(headers, mode="legacy") as client:
                    over_mcp = await client.call_tool(
                        "send_message", sent("repo/peer", f"mcp {tenant}")
                    )
                assert over_mcp.structured_content["state"] == "submitted"
                over_a2a = await a2a_post(served, "repo/peer", tenant, f"a2a {tenant}")
                assert over_a2a.status_code == 200, over_a2a.text
            mail = {t: await take(served, peers[t]) for t in TENANTS}
            # The takes emptied both boxes: nothing more arrives from the other.
            mail_box = await app.resolve(Mail)
            again = {
                t: await mail_box.take(t, peers[t][KEY], peers[t][TOKEN])
                for t in TENANTS
            }
    for tenant in TENANTS:
        assert sorted((m["from"], m["text"]) for m in mail[tenant]) == [
            ("a2a", f"a2a {tenant}"),
            ("alice", f"mcp {tenant}"),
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
