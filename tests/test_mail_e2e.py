"""The whole mail path end to end (MAIL-3 to MAIL-6, MBR-3): the real composition, its
lifespan and Docket worker, and members speaking to the HTTP routes. Nothing inside
Hotline is faked, and no backend is reached: mail runs no turn."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from kubed.mcp import QuickMCP
from kubed.mcp.queue import Inbox

from kubed.hotline.domain import TaskState
from kubed.hotline.main import create_app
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
    """The member's mail, taken over HTTP: the route waits for it."""
    async with asyncio.timeout(ENDS):
        while True:
            reply = await served.http.post(
                f"/members/{joined['member_key']}/inbox/take",
                json={"wait": 1},
                headers={TOKEN: joined["member_token"]},
            )
            if reply.status_code == 200:
                return list(reply.json()["messages"])


async def test_an_unanswered_mail_expires_on_the_real_worker(engine) -> None:
    app: QuickMCP = build(engine, {"answer_timeout": 1, "message_ttl": 30}, task_ttl=60)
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
    assert record.status_message == "no answer from idle"
    assert size == 1  # the message outlives its task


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
