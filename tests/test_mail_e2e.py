"""The whole mail path end to end (MAIL-3 to MAIL-6, MBR-3): the real composition, its
lifespan and Docket worker, and members speaking to the HTTP routes. Nothing inside
Hotline is faked, and no backend is reached: mail runs no turn."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from a2a.types import TaskState as A2AState
from kubed.mcp import QuickMCP
from kubed.mcp.queue import Inbox

from kubed.hotline.caller import A2A_ANONYMOUS
from kubed.hotline.domain import TaskState
from kubed.hotline.main import create_app
from tests.a2a_sdk import a2a_client, a2a_send
from tests.fakes import until
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, Served, config, serving, stored

pytestmark = pytest.mark.unit

TOKEN = "Hotline-Member-Token"


def build(engine: dict[str, Any], members: dict[str, Any] | None = None, **hub: Any):
    return create_app({**config(engine, **hub), "members": members or {}})


async def join(served: Served, namespace: str, name: str) -> dict[str, str]:
    reply = await served.http.post(
        "/members/register", json={"namespace": namespace, "name": name}
    )
    assert reply.status_code == 200, reply.text
    return reply.json()


async def take(served: Served, joined: dict[str, str]) -> list[dict[str, Any]]:
    """The member's mail, taken over HTTP once some has arrived."""
    found: list[dict[str, Any]] = []

    async def arrived() -> bool:
        reply = await served.http.post(
            f"/members/{joined['member_key']}/inbox/take",
            json={},
            headers={TOKEN: joined["member_token"]},
        )
        if reply.status_code == 200:
            found.extend(reply.json()["messages"])
        return bool(found)

    await until(arrived, timeout=ENDS)
    return found


async def test_an_untaken_mail_expires_on_the_real_worker(engine) -> None:
    app: QuickMCP = build(engine, {"undelivered_ttl": 1}, task_ttl=60)
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        joined = await join(served, "default", "idle")
        async with asyncio.timeout(ENDS):
            sent = await c.call_tool(
                "send_message", {"to": "idle", "message": "hi", "wait_seconds": 0}
            )
            task_id = sent.structured_content["task_id"]
            assert sent.structured_content["state"] == "submitted"

            async def failed() -> bool:
                return (await stored(app, task_id)).state == TaskState.FAILED

            await until(failed, timeout=ENDS)
            record = await stored(app, task_id)
            size = await (await app.resolve(Inbox)).size(joined["member_key"])
    assert record.status_message == "never picked up: idle"
    assert size == 0


async def test_the_exchange_over_http_from_an_a2a_client(engine) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        joined = await join(served, "default", "scribe")
        _, client = await a2a_client(served.http, "scribe")
        async with asyncio.timeout(ENDS):
            sender = asyncio.ensure_future(a2a_send(client, "what is 2+2?"))
            [message] = await take(served, joined)
            assert message["text"] == "what is 2+2?"
            working = await stored(app, message["task_id"], A2A_ANONYMOUS)
            assert working.state == TaskState.WORKING
            headers = {TOKEN: joined["member_token"]}
            base = f"/members/{joined['member_key']}"
            replied = await served.http.post(
                f"{base}/reply",
                json={"task_id": message["task_id"], "text": "four"},
                headers=headers,
            )
            assert replied.status_code == 204
            acked = await served.http.post(
                f"{base}/inbox/ack", json={"ids": [message["id"]]}, headers=headers
            )
            assert acked.json() == {"acked": 1}
            task = await sender
        size = await (await app.resolve(Inbox)).size(joined["member_key"])
    assert task.status.state == A2AState.TASK_STATE_COMPLETED
    assert task.status.message.parts[0].text == "four"
    assert size == 0


async def test_the_exchange_over_http_from_an_mcp_send(engine) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        joined = await join(served, "ops", "scribe")
        async with asyncio.timeout(ENDS):
            sender = asyncio.ensure_future(
                c.call_tool("send_message", {"to": "ops/scribe", "message": "hello"})
            )
            [message] = await take(served, joined)
            await served.http.post(
                f"/members/{joined['member_key']}/reply",
                json={"task_id": message["task_id"], "text": "hi back"},
                headers={TOKEN: joined["member_token"]},
            )
            out = (await sender).structured_content
    assert (out["state"], out["reply"]) == ("completed", "hi back")


async def test_mail_to_an_open_name_is_taken_after_the_join(engine) -> None:
    app = build(engine, {"namespaces": [{"name": "open", "mailbox": "open"}]})
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        async with asyncio.timeout(ENDS):
            sent = await c.call_tool(
                "send_message",
                {"to": "open/late", "message": "early", "wait_seconds": 0},
            )
            task_id = sent.structured_content["task_id"]
            assert sent.structured_content["state"] == "submitted"
            joined = await join(served, "open", "late")
            [message] = await take(served, joined)
            record = await stored(app, task_id)
    assert (message["task_id"], message["text"]) == (task_id, "early")
    assert record.state == TaskState.WORKING
