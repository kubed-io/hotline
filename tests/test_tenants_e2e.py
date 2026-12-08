"""Tenants end to end (TNT-4, TNT-5, TNT-15): the real composition, its lifespan and
Docket worker, and the real ``openai_responses`` backend speaking to ``OpenAIMock``.
Nothing inside Hotline is faked. A turn, a cancel and a mail timer each run in the
tenant that started them, and a client that never names a tenant is served as it
always was. The module takes ``engine``, so it runs on the memory engine and, with a
Redis at hand, on Redis too."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from a2a.types import CancelTaskRequest, GetTaskRequest
from a2a.types import TaskState as A2AState
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import QuickMCP
from kubed.mcp.store import Store

from kubed.hotline.caller import A2A_ANONYMOUS
from kubed.hotline.domain import TaskNotFound, TaskState
from kubed.hotline.hub import TaskRecords
from kubed.hotline.main import create_app
from tests.a2a_sdk import a2a_client, a2a_send
from tests.fakes import until
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, Served, config, posts, serving, stored

pytestmark = pytest.mark.unit

WORK, PERSONAL = "work", "personal"
TENANT = "Hotline-Tenant"
TOKEN = "Hotline-Member-Token"
AGENT = "default/assistant"


def build(engine: dict[str, Any], members: dict[str, Any] | None = None) -> QuickMCP:
    return create_app({**config(engine), "members": members or {}})


def in_tenant(tenant: str) -> dict[str, str]:
    return {TENANT: tenant}


async def missing(app: QuickMCP, task_id: str, caller: str, tenant: str) -> None:
    with pytest.raises(TaskNotFound):
        await stored(app, task_id, caller, tenant=tenant)


async def cursor_in(
    app: QuickMCP, tenant: str, caller: str, task_id: str
) -> str | None:
    """The backend cursor of the conversation of a task, read in ``tenant``."""
    task = await stored(app, task_id, caller, tenant=tenant)
    records = await app.resolve(TaskRecords)
    context = await records.context(tenant, caller, AGENT, task.context_id)
    assert context is not None
    return context.backend_cursor


async def test_a_turn_runs_in_the_tenant_that_sent_it(engine) -> None:
    app = build(engine)
    mock = OpenAIMock()
    async with serving(app, mock) as served:
        async with asyncio.timeout(ENDS):
            async with served.mcp(in_tenant(WORK), mode="legacy") as legacy:
                sent = await legacy.call_tool(
                    "send_message", {"to": "assistant", "message": "one"}
                )
            path_b = sent.structured_content
            async with served.mcp(in_tenant(WORK)) as tasks:
                running = await call_tool_task(
                    tasks, "send_message", {"to": "assistant", "message": "two"}
                )
                path_a = (await running.result()).structured_content
            _, client = await a2a_client(served.http, "assistant", tenant=WORK)
            task = await a2a_send(client, "three")
            seen = posts(mock)
            turns = [
                (path_b["task_id"], "default/anonymous"),
                (path_a["task_id"], "default/anonymous"),
                (task.id, "default/a2a"),
            ]
            records = [await stored(app, i, c, tenant=WORK) for i, c in turns]
            for task_id, caller in turns:
                await missing(app, task_id, caller, PERSONAL)
                await missing(app, task_id, caller, "default")
            cursors = [await cursor_in(app, WORK, c, i) for i, c in turns]
            store = await app.resolve(Store)
            keys = [k async for k in store.keys("") if ":ctx:" in k]
    assert [(p["state"], p["message"]) for p in (path_b, path_a)] == [
        ("completed", "turn 1"),
        ("completed", "turn 1"),
    ]
    assert task.status.state == A2AState.TASK_STATE_COMPLETED
    assert [r.state for r in records] == [TaskState.COMPLETED] * 3
    assert [r.tenant for r in records] == [WORK] * 3
    assert sorted(p.json["input"] for p in seen) == ["one", "three", "two"]
    assert all(cursors), cursors
    assert keys and all(k.startswith(f"t:{WORK}:") for k in keys), keys


async def test_the_same_agent_in_two_tenants_keeps_two_conversations(engine) -> None:
    app = build(engine)
    mock = OpenAIMock()
    async with serving(app, mock) as served:
        async with asyncio.timeout(ENDS):
            first: dict[str, dict[str, Any]] = {}
            for tenant in (WORK, PERSONAL):
                async with served.mcp(in_tenant(tenant), mode="legacy") as client:
                    sent = await client.call_tool(
                        "send_message", {"to": "assistant", "message": f"hi {tenant}"}
                    )
                    first[tenant] = sent.structured_content
            # The same context id, named in each tenant: each continues its own.
            second: dict[str, dict[str, Any]] = {}
            for tenant in (WORK, PERSONAL):
                async with served.mcp(in_tenant(tenant), mode="legacy") as client:
                    sent = await client.call_tool(
                        "send_message",
                        {
                            "to": "assistant",
                            "message": f"again {tenant}",
                            "context_id": first[tenant]["context_id"],
                        },
                    )
                    second[tenant] = sent.structured_content
            cursors = {
                t: await cursor_in(app, t, "default/anonymous", first[t]["task_id"])
                for t in (WORK, PERSONAL)
            }
        seen = {p.json["input"]: p.json for p in posts(mock)}
    assert first[WORK]["context_id"] != first[PERSONAL]["context_id"]
    assert [second[t]["context_id"] for t in (WORK, PERSONAL)] == [
        first[t]["context_id"] for t in (WORK, PERSONAL)
    ]
    assert [second[t]["message"] for t in (WORK, PERSONAL)] == ["turn 2", "turn 2"]
    for tenant in (WORK, PERSONAL):
        assert "previous_response_id" not in seen[f"hi {tenant}"]
    work_prev = seen[f"again {WORK}"]["previous_response_id"]
    personal_prev = seen[f"again {PERSONAL}"]["previous_response_id"]
    assert work_prev != personal_prev
    assert cursors[WORK] != cursors[PERSONAL]


async def test_a_cancel_reaches_its_tenants_turn(engine) -> None:
    app = build(engine)
    mock = OpenAIMock()
    async with serving(app, mock) as served:
        async with asyncio.timeout(ENDS):
            clients = {}
            for tenant in (WORK, PERSONAL):
                _, clients[tenant] = await a2a_client(
                    served.http, "assistant", tenant=tenant, polling=True
                )
            tasks = {t: await a2a_send(clients[t], "gated") for t in clients}
            await until(lambda: mock.waiting == 2, timeout=ENDS)
            cancelled = await clients[WORK].cancel_task(
                CancelTaskRequest(id=tasks[WORK].id, tenant=WORK)
            )

            async def work_ended() -> bool:
                record = await stored(app, tasks[WORK].id, "default/a2a", tenant=WORK)
                return record.state == TaskState.CANCELLED

            await until(work_ended, timeout=ENDS)
            still = await stored(
                app, tasks[PERSONAL].id, "default/a2a", tenant=PERSONAL
            )
            mock.gate.set()

            async def personal_done() -> bool:
                record = await stored(
                    app, tasks[PERSONAL].id, "default/a2a", tenant=PERSONAL
                )
                return record.state == TaskState.COMPLETED

            await until(personal_done, timeout=ENDS)
            polled = await clients[PERSONAL].get_task(
                GetTaskRequest(id=tasks[PERSONAL].id, tenant=PERSONAL)
            )
            ended = await stored(app, tasks[WORK].id, "default/a2a", tenant=WORK)
    assert A2AState.Name(cancelled.status.state) == "TASK_STATE_CANCELED"
    assert ended.state == TaskState.CANCELLED
    assert still.state in (TaskState.SUBMITTED, TaskState.WORKING)
    assert polled.status.state == A2AState.TASK_STATE_COMPLETED


async def join(served: Served, tenant: str, name: str) -> dict[str, str]:
    reply = await served.http.post(
        "/members/register",
        json={"namespace": "default", "name": name},
        headers=in_tenant(tenant),
    )
    assert reply.status_code == 200, reply.text
    return {**reply.json(), "tenant": tenant}


async def take(served: Served, joined: dict[str, str], wait: int) -> list[Any]:
    reply = await served.http.post(
        f"/members/{joined['member_key']}/inbox/take",
        json={"wait": wait},
        headers={TOKEN: joined["member_token"], TENANT: joined["tenant"]},
    )
    if reply.status_code == 204:  # nothing in the box
        return []
    assert reply.status_code == 200, reply.text
    return list(reply.json()["messages"])


async def test_mail_in_a_tenant_wakes_nobody_else_and_expires_in_its_tenant(
    engine,
) -> None:
    app = build(engine, {"answer_timeout": 1, "message_ttl": 30})
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            members = {t: await join(served, t, "helper") for t in (WORK, PERSONAL)}
            sender: dict[str, Any] = {}
            for tenant in (WORK, PERSONAL):
                _, sender[tenant] = await a2a_client(
                    served.http, "helper", tenant=tenant, polling=True
                )
            # Personal first: a second send supersedes the first in personal only,
            # and the member answers the second well before any timer.
            old = await a2a_send(sender[PERSONAL], "old")
            new = await a2a_send(sender[PERSONAL], "new")
            taken = await take(served, members[PERSONAL], 1)
            message = taken[-1]
            answered = await served.http.post(
                f"/members/{members[PERSONAL]['member_key']}/send",
                json={"to": A2A_ANONYMOUS, "text": "done"},
                headers={
                    TOKEN: members[PERSONAL]["member_token"],
                    TENANT: PERSONAL,
                },
            )
            assert answered.status_code == 200, answered.text
            mine = await a2a_send(sender[WORK], "ping")
            [mail] = await take(served, members[WORK], 1)
            nobody = await take(served, members[PERSONAL], 0)

            async def failed() -> bool:
                record = await stored(app, mine.id, "default/a2a", tenant=WORK)
                return record.state == TaskState.FAILED

            await until(failed, timeout=ENDS)
            expired = await stored(app, mine.id, "default/a2a", tenant=WORK)
            superseded = await stored(app, old.id, "default/a2a", tenant=PERSONAL)
            untouched = await stored(app, new.id, "default/a2a", tenant=PERSONAL)
            await missing(app, mine.id, "default/a2a", PERSONAL)
            await missing(app, new.id, "default/a2a", WORK)
    assert message["text"] == "new"
    assert mail["text"] == "ping"
    assert nobody == []
    assert expired.status_message.startswith("no answer from")
    assert superseded.state == TaskState.CANCELLED
    assert untouched.state == TaskState.COMPLETED


async def test_default_still_works_with_no_tenant_anywhere(engine) -> None:
    app = build(engine)
    mock = OpenAIMock()
    async with serving(app, mock) as served:
        async with asyncio.timeout(ENDS):
            async with served.mcp(mode="legacy") as client:
                sent = (
                    await client.call_tool(
                        "send_message", {"to": "assistant", "message": "hi"}
                    )
                ).structured_content
                polled = (
                    await client.call_tool("get_task", {"task_id": sent["task_id"]})
                ).structured_content
            card, a2a = await a2a_client(served.http, "assistant")
            task = await a2a_send(a2a, "hello")
            got = await a2a.get_task(GetTaskRequest(id=task.id))
            record = await stored(app, sent["task_id"])
            theirs = await stored(app, task.id, "default/a2a")
            joined = await served.http.post(
                "/members/register", json={"namespace": "default", "name": "m"}
            )
            listed = await served.http.get("/agents")
            raw = await served.http.get("/agents/assistant/.well-known/agent-card.json")
    assert (sent["state"], sent["message"]) == ("completed", "turn 1")
    assert polled == sent
    assert got == task
    assert task.status.state == A2AState.TASK_STATE_COMPLETED
    assert (record.tenant, theirs.tenant) == ("default", "default")
    assert [i.tenant for i in card.supported_interfaces] == [""]
    assert all("tenant" not in i for i in raw.json()["supportedInterfaces"])
    assert joined.status_code == 200 and listed.status_code == 200
