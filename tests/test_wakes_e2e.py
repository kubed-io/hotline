"""Wakes end to end on the real worker (MAIL-7 to MAIL-10, MAIL-17, MAIL-18, MAIL-21):
the real composition, its lifespan and Docket worker, and members and wakers speaking to
the HTTP routes. A ``stuck:``, ``lapse:`` or ``hook:`` timer is fired by Docket itself,
so each wait here is a bounded poll or listen of the real state, never a sleep. The
wake webhook is a route added to the backend mock, which every outgoing request reaches.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from kubed.mcp import QuickMCP
from kubed.mcp.bus import Bus
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from kubed.hotline.domain import DEFAULT_TENANT
from kubed.hotline.hub import MemberRecords
from kubed.hotline.hub.records import topic
from kubed.hotline.main import create_app
from tests.fakes import until
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, Served, config, serving

# The real ``stuck:`` timer is 1 s and Docket's poll lags it: a generous bound.
LATE = 20.0

pytestmark = pytest.mark.unit

TENANT = "Hotline-Tenant"
WORK = "work"
IN_WORK = {TENANT: WORK}
SENTINEL = {"sentinel": True}


def build(engine: dict[str, Any], members: dict[str, Any]) -> QuickMCP:
    return create_app({**config(engine), "members": members})


class Heard:
    """What one topic of a tenant carried since it was listened to. ``settled()`` waits
    for a sentinel published after the call, so every message published before it has
    been read."""

    def __init__(self, publish: Any) -> None:
        self.events: list[dict[str, Any]] = []
        self._publish = publish
        self._sentinel = asyncio.Event()

    async def settled(self) -> list[dict[str, Any]]:
        self._sentinel.clear()
        await self._publish(SENTINEL)
        async with asyncio.timeout(ENDS):
            await self._sentinel.wait()
        return self.events

    def take(self, message: dict[str, Any]) -> None:
        if message == SENTINEL:
            self._sentinel.set()
        else:
            self.events.append(message)


@asynccontextmanager
async def hearing(
    app: QuickMCP, engine: dict[str, Any], tenant: str, name: str
) -> AsyncIterator[Heard]:
    """Listens on a tenant's topic from before the block until its end: on Redis
    through redis-py on the literal channel ``<prefix>:bus:t:<tenant>:<name>``, which
    holds Hotline to its documented wire name; on memory through ``Bus.listen``."""
    bus = await app.resolve(Bus)
    name_ = topic(tenant, name)
    if engine["store"]["engine"] == "redis":
        import redis.asyncio

        channel = f"{engine['store']['prefix']}:bus:t:{tenant}:{name}"
        client = redis.asyncio.Redis(**engine["redis"])
        pubsub = client.pubsub()
        await pubsub.subscribe(channel)
        async with asyncio.timeout(ENDS):
            while True:
                reply = await pubsub.get_message(
                    ignore_subscribe_messages=False, timeout=0.1
                )
                if reply is not None and reply["type"] == "subscribe":
                    break

        async def publish(message: Any) -> None:
            await client.publish(channel, json.dumps(message))

        heard = Heard(publish)

        async def read() -> None:
            while True:
                reply = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=0.1
                )
                if reply is not None and reply["type"] == "message":
                    heard.take(json.loads(reply["data"]))

        reader = asyncio.create_task(read())
        try:
            yield heard
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            with contextlib.suppress(Exception):
                await pubsub.aclose()
            await client.aclose()
        return

    async def publish(message: Any) -> None:
        await bus.publish(name_, message)

    heard = Heard(publish)
    async with bus.listen(name_) as listener:

        async def read_bus() -> None:
            async for message in listener:
                heard.take(message)

        reader = asyncio.create_task(read_bus())
        try:
            yield heard
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)


async def join(
    served: Served, namespace: str, name: str, headers: dict[str, str] | None = None
) -> dict[str, str]:
    reply = await served.http.post(
        "/members/register",
        json={"namespace": namespace, "name": name},
        headers=headers or {},
    )
    assert reply.status_code == 200, reply.text
    return reply.json()


async def agents(served: Served, query: str, headers: dict[str, str]) -> dict[str, Any]:
    reply = await served.http.get(f"/agents?{query}", headers=headers)
    assert reply.status_code == 200, reply.text
    return {a["name"]: a for a in reply.json()["agents"]}


async def test_mail_to_an_open_name_wakes_claims_sticks_and_redrives(engine) -> None:
    app = build(engine, {"namespaces": [{"name": "open", "mailbox": "open"}]})
    async with (
        serving(app, OpenAIMock()) as served,
        served.mcp(IN_WORK, mode="legacy") as c,
        hearing(app, engine, WORK, "wake") as wakes,
        hearing(app, engine, WORK, "wake.stuck") as sticks,
    ):
        async with asyncio.timeout(ENDS):
            sent = await c.call_tool(
                "send_message",
                {"to": "open/late", "message": "hello", "wait_seconds": 0},
            )
            task_id = sent.structured_content["task_id"]
            await until(lambda: wakes.events, timeout=ENDS)
            [first] = wakes.events
            key = first["member_key"]
            # The waker could not start: its failed claim moves the box.
            failed = await served.http.post(
                f"/members/{key}/wake/claim",
                json={"by": "waker", "failed": True, "note": "x"},
                headers=IN_WORK,
            )
            await until(lambda: sticks.events, timeout=ENDS)
            [stuck] = sticks.events
            listed = await agents(served, "wake=stuck", IN_WORK)
            plain = await agents(served, "namespace=open", IN_WORK)
            redriven = await served.http.post(f"/members/{key}/wake", headers=IN_WORK)
            await until(lambda: len(wakes.events) == 2, timeout=ENDS)
            second = wakes.events[1]
            claimed = await served.http.post(
                f"/members/{key}/wake/claim",
                json={"by": "waker", "attempt": 2},
                headers=IN_WORK,
            )
            after_claim = await agents(served, "wake=claimed", IN_WORK)
            await join(served, "open", "late", IN_WORK)
            records = await app.resolve(MemberRecords)
            cleared = await records.wake(WORK, key)
            after_join = [
                await agents(served, f"wake={state}", IN_WORK)
                for state in ("pending", "claimed", "stuck")
            ]
            elsewhere = await agents(served, "wake=stuck", {})
            await wakes.settled()
            await sticks.settled()
    assert (first["tenant"], first["agent"], first["attempt"]) == (WORK, "open/late", 1)
    assert (first["task_id"], first["waiting"]) == (task_id, 1)
    assert failed.status_code == 200, failed.text
    assert (stuck["member_key"], stuck["wake"]["state"]) == (key, "stuck")
    assert stuck["wake"]["attempt"] == 1
    assert listed["late"]["wake"]["member_key"] == key
    assert listed["late"]["wake"]["state"] == "stuck"
    assert "late" not in plain
    assert redriven.status_code == 200, redriven.text
    assert (redriven.json()["state"], redriven.json()["attempt"]) == ("pending", 2)
    assert (second["member_key"], second["attempt"]) == (key, 2)
    assert claimed.status_code == 200, claimed.text
    assert (claimed.json()["state"], claimed.json()["by"]) == ("claimed", "waker")
    assert after_claim["late"]["wake"]["by"] == "waker"
    assert cleared is None
    assert all("late" not in listing for listing in after_join)
    assert "late" not in elsewhere  # the default tenant has no such box
    assert len(wakes.events) == 2
    assert len(sticks.events) == 1


async def test_a_lapse_wakes_through_the_real_timer(engine) -> None:
    # The presence must outlast the join, the send and the check below on a slow
    # runner (#98), and still lapse well inside ENDS.
    app = build(engine, {"ttl": 3, "join_ttl": 3, "answer_timeout": 30})
    async with (
        serving(app, OpenAIMock()) as served,
        served.mcp(mode="legacy") as c,
        hearing(app, engine, DEFAULT_TENANT, "wake") as wakes,
    ):
        async with asyncio.timeout(ENDS):
            joined = await join(served, "default", "sleeper")
            sent = await c.call_tool(
                "send_message", {"to": "sleeper", "message": "hi", "wait_seconds": 0}
            )
            assert sent.structured_content["state"] == "submitted"
            # The member is present, so the send woke nobody; no heartbeat follows.
            assert wakes.events == []
            await until(lambda: wakes.events, timeout=ENDS)
            events = await wakes.settled()
    [event] = events
    assert event["member_key"] == joined["member_key"]
    assert (event["agent"], event["attempt"], event["waiting"]) == (
        "default/sleeper",
        1,
        1,
    )
    # A wake sent because a presence ended names no one message.
    assert (event["task_id"], event["message_id"]) == (None, None)


async def test_a_webhook_claims_through_the_real_worker(engine) -> None:
    app = build(
        engine,
        {
            "namespaces": [
                {
                    "name": "ops",
                    "wake": {"webhook": {"url": "http://openai.example.com/wake"}},
                }
            ]
        },
    )
    mock = OpenAIMock()
    posted: list[dict[str, Any]] = []

    async def hook(request: Request) -> JSONResponse:
        posted.append(await request.json())
        return JSONResponse({"by": "waker", "ref": "job/1"})

    mock.app.router.routes.append(Route("/wake", hook, methods=["POST"]))
    async with serving(app, mock) as served, served.mcp(mode="legacy") as c:
        joined = await join(served, "ops", "sleeper")
        left = await served.http.delete(
            f"/members/{joined['member_key']}",
            headers={"Hotline-Member-Token": joined["member_token"]},
        )
        assert left.status_code == 204
        records = await app.resolve(MemberRecords)
        async with asyncio.timeout(ENDS):
            await c.call_tool(
                "send_message",
                {"to": "ops/sleeper", "message": "hi", "wait_seconds": 0},
            )

            async def claimed() -> bool:
                wake = await records.wake(DEFAULT_TENANT, joined["member_key"])
                return wake is not None and wake.state == "claimed"

            await until(claimed, timeout=ENDS)
            wake = await records.wake(DEFAULT_TENANT, joined["member_key"])
    assert wake is not None
    assert (wake.by, wake.ref, wake.attempt) == ("waker", "job/1", 1)
    [event] = posted
    assert event["member_key"] == joined["member_key"]
    assert (event["agent"], event["attempt"]) == ("ops/sleeper", 1)


async def test_the_real_stuck_timer_moves_an_unclaimed_wake(engine) -> None:
    app = build(
        engine,
        {
            "namespaces": [
                {"name": "open", "mailbox": "open", "wake": {"stuck_after": 1}}
            ]
        },
    )
    async with (
        serving(app, OpenAIMock()) as served,
        served.mcp(IN_WORK, mode="legacy") as c,
        hearing(app, engine, WORK, "wake") as wakes,
        hearing(app, engine, WORK, "wake.stuck") as sticks,
    ):
        async with asyncio.timeout(LATE):
            await c.call_tool(
                "send_message",
                {"to": "open/late", "message": "hello", "wait_seconds": 0},
            )
            await until(lambda: sticks.events, timeout=LATE)
            [stuck] = sticks.events
            listed = await agents(served, "wake=stuck", IN_WORK)
            await wakes.settled()
            await sticks.settled()
    assert (stuck["wake"]["state"], stuck["wake"]["attempt"]) == ("stuck", 1)
    assert listed["late"]["wake"]["state"] == "stuck"
    assert len(wakes.events) == 1 and len(sticks.events) == 1
