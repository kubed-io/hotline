"""Posting mail: a send to a member is a task and a message in its box, and a timer
that fails the task if nobody takes it (MAIL-3 to MAIL-5, MAIL-16's ``expire:``)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from fastmcp import Client
from fastmcp_tasks.client import call_tool_task
from kubed.mcp.queue import Inbox

from kubed.hotline.domain import (
    Registration,
    SendRequest,
    TaskState,
    UnknownAgent,
)
from kubed.hotline.hub import Hub, Mail, Members
from kubed.hotline.hub.mail import never_picked_up
from kubed.hotline.mcp.tools import STILL_WORKING
from tests.a2a_client import rpc
from tests.fakes import FakeDocket, Scripted, wire

pytestmark = pytest.mark.unit

TTL = 120
ENDS = 5.0


@pytest.fixture
def app(state):
    """Mail to ``ops`` needs a joined member; ``open`` is an open namespace."""
    return state(
        members={
            "undelivered_ttl": TTL,
            "namespaces": [{"name": "open", "mailbox": "open"}],
        }
    )


@pytest.fixture
async def inbox(app) -> Inbox:
    return await app.resolve(Inbox)


@pytest.fixture
async def mail(app) -> Mail:
    return await app.resolve(Mail)


@pytest.fixture
async def service(app) -> Members:
    return await app.resolve(Members)


async def join(service: Members, name: str = "x", namespace: str = "ops") -> str:
    joined = await service.register(Registration(namespace=namespace, name=name))
    return joined.member_key


async def waiting(inbox: Inbox, box: str) -> list[Any]:
    """What the box holds, taken by a reader of the test's own (never acked)."""
    return [m for _, m in await inbox.take(box, reader="the-test", count=100)]


def mail_ids(docket: FakeDocket) -> list[str]:
    return [key for key, _ in docket.added if key.startswith("expire:")]


# --- Posting ---


async def test_a_send_to_an_online_member_is_mail(
    hub: Hub, docket, inbox, records, service
) -> None:
    key = await join(service)
    record = await hub.send("alice", SendRequest(to="ops/x", message="hello"), wait=0)
    assert record.state == TaskState.SUBMITTED
    assert record.box == key
    assert record.agent == "ops/x"
    assert await waiting(inbox, key) == [
        {
            "task_id": record.task_id,
            "context_id": record.context_id,
            "from": "alice",
            "text": "hello",
        }
    ]
    assert [k for k, _ in docket.added] == [f"expire:{record.task_id}"]
    assert docket.added[0][1] == (record.task_id, key, docket.added[0][1][2])
    assert not any(k.startswith("turn:") for k, _ in docket.added)
    stored = await records.get(record.task_id)
    assert stored is not None and stored.state == TaskState.SUBMITTED


async def test_the_expiry_is_scheduled_at_undelivered_ttl(
    hub: Hub, docket, service
) -> None:
    await join(service)
    before = datetime.now(UTC)
    record = await hub.send("alice", SendRequest(to="ops/x", message="hi"), wait=0)
    after = datetime.now(UTC)
    when = docket.whens[f"expire:{record.task_id}"]
    assert when.tzinfo is not None
    assert before + timedelta(seconds=TTL) <= when <= after + timedelta(seconds=TTL)


async def test_a_send_to_an_offline_member_is_mail(
    hub: Hub, docket, inbox, service
) -> None:
    joined = await service.register(Registration(namespace="ops", name="x"))
    await service.leave(joined.member_key, joined.member_token)
    record = await hub.send("alice", SendRequest(to="ops/x", message="hi"), wait=0)
    assert record.state == TaskState.SUBMITTED
    assert record.box == joined.member_key
    assert len(await waiting(inbox, joined.member_key)) == 1
    assert mail_ids(docket) == [f"expire:{record.task_id}"]


async def test_a_send_to_an_open_name_nobody_holds_is_mail(
    hub: Hub, docket, inbox, service
) -> None:
    record = await hub.send("alice", SendRequest(to="open/ghost", message="hi"), wait=0)
    assert record.state == TaskState.SUBMITTED
    assert record.box is not None and record.box.startswith("mbr_")
    assert await waiting(inbox, record.box) == [
        {
            "task_id": record.task_id,
            "context_id": record.context_id,
            "from": "alice",
            "text": "hi",
        }
    ]
    assert mail_ids(docket) == [f"expire:{record.task_id}"]
    # The later join of that name takes the box (MAIL-6).
    assert await join(service, "ghost", "open") == record.box


async def test_the_message_joins_the_text_parts_of_the_send(
    hub: Hub, inbox, service
) -> None:
    key = await join(service)
    record = await hub.send("alice", SendRequest(to="ops/x", message="a\nb"), wait=0)
    [sent] = await waiting(inbox, key)
    assert sent["text"] == "a\nb"
    assert record.box == key


async def test_a_send_with_a_context_keeps_it(hub: Hub, inbox, service) -> None:
    key = await join(service)
    first = await hub.send("alice", SendRequest(to="ops/x", message="one"), wait=0)
    [sent] = await waiting(inbox, key)
    assert sent["context_id"] == first.context_id


# --- Refusals ---


async def test_a_send_to_a_name_with_no_box_is_unknown(
    hub: Hub, docket, records
) -> None:
    with pytest.raises(UnknownAgent):
        await hub.send("alice", SendRequest(to="ops/nobody", message="hi"), wait=0)
    with pytest.raises(UnknownAgent):
        # ``registered`` is the default mode: no box without a member.
        await hub.send("alice", SendRequest(to="elsewhere/x", message="hi"), wait=0)
    assert docket.added == []


async def test_a_send_to_a_configured_agent_still_runs_its_backend(
    hub: Hub, docket, scripted: Scripted, inbox
) -> None:
    from tests.fakes import completed

    wire(docket, hub)
    scripted.results = [completed("hi")]
    record = await hub.send("alice", SendRequest(to="assistant", message="hi"), wait=5)
    assert record.state == TaskState.COMPLETED
    assert record.box is None
    assert scripted.sent == ["hi"]
    assert [k for k, _ in docket.added] == [f"turn:{record.task_id}:1"]


async def test_a_send_to_a_member_has_no_member_mail_refusal() -> None:
    from kubed.hotline.hub import hub as hub_module

    assert not hasattr(hub_module, "MEMBER_MAIL")
    assert not hasattr(hub_module.Hub, "_refuse_member")


async def test_an_open_namespace_never_boxes_a_configured_name(
    hub: Hub, docket, scripted: Scripted
) -> None:
    from tests.fakes import completed

    wire(docket, hub)
    scripted.results = [completed("hi")]
    record = await hub.send("alice", SendRequest(to="assistant", message="hi"), wait=5)
    assert record.box is None


# --- The doors ---


async def test_mcp_path_b_returns_the_submitted_task_and_how_to_poll(
    app, hub: Hub, docket, inbox, service, scripted: Scripted
) -> None:
    key = await join(service)
    result = await app.server.call_tool(
        "send_message", {"to": "ops/x", "message": "hi", "wait_seconds": 0.05}
    )
    out = result.structured_content
    assert out["state"] == "submitted"
    assert out["agent"] == "ops/x"
    assert out["status_message"] == STILL_WORKING.format(task_id=out["task_id"])
    assert len(await waiting(inbox, key)) == 1
    assert scripted.sent == []
    assert not any(k.startswith("turn:") for k, _ in docket.added)


async def test_mcp_path_a_waits_bounded_and_runs_no_turn(
    app, hub: Hub, docket, inbox, service, scripted: Scripted, monkeypatch
) -> None:
    from kubed.hotline.hub import Turns

    async def enqueue(self: Turns, task_id: str, number: int) -> str:
        raise AssertionError("mail queues no turn")

    async def run_turn(self: Hub, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("mail runs no turn")

    monkeypatch.setattr(Turns, "enqueue", enqueue)
    monkeypatch.setattr(Hub, "run_turn", run_turn)
    key = await join(service)
    async with Client(app.server) as client:
        task = await call_tool_task(
            client,
            "send_message",
            {"to": "ops/x", "message": "hi", "wait_seconds": 0.05},
        )
        result = await asyncio.wait_for(task.result(), ENDS)
    out = result.structured_content
    assert out["state"] == "submitted"
    assert out["status_message"] == STILL_WORKING.format(task_id=out["task_id"])
    assert len(await waiting(inbox, key)) == 1
    assert scripted.sent == []


async def test_a2a_send_message_to_a_member_returns_the_submitted_task(
    app, hub: Hub, docket, inbox, service, scripted: Scripted
) -> None:
    key = await join(service)
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as http:
        answer = await rpc(
            http,
            "SendMessage",
            {
                "message": {
                    "messageId": "m1",
                    "role": "ROLE_USER",
                    "parts": [{"text": "hello"}],
                },
                "configuration": {"returnImmediately": True},
            },
            path="/agents/ops/x/a2a",
        )
    task = answer.json()["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_SUBMITTED"
    [sent] = await waiting(inbox, key)
    assert sent["task_id"] == task["id"]
    assert sent["text"] == "hello"
    assert scripted.sent == []
    assert not any(k.startswith("turn:") for k, _ in docket.added)


# --- Expiry ---


async def test_firing_expiry_fails_a_submitted_task_and_empties_the_box(
    hub: Hub, docket, inbox, mail, records, service
) -> None:
    wire(docket, hub, mail)
    key = await join(service)
    record = await hub.send("alice", SendRequest(to="ops/x", message="hi"), wait=0)
    await docket.fire(f"expire:{record.task_id}")
    stored = await records.get(record.task_id)
    assert stored is not None
    assert stored.state == TaskState.FAILED
    assert stored.status_message == "never picked up: ops/x"
    assert stored.status_message == never_picked_up(record.agent)
    assert await inbox.size(key) == 0


async def test_the_expiry_names_a_default_namespace_member_bare(
    hub: Hub, docket, mail, records, service
) -> None:
    wire(docket, hub, mail)
    await join(service, "x", "default")
    record = await hub.send("alice", SendRequest(to="x", message="hi"), wait=0)
    await docket.fire(f"expire:{record.task_id}")
    stored = await records.get(record.task_id)
    assert stored is not None and stored.status_message == "never picked up: x"


async def test_firing_expiry_on_a_working_task_only_acks(
    hub: Hub, docket, inbox, mail, records, service
) -> None:
    wire(docket, hub, mail)
    key = await join(service)
    record = await hub.send("alice", SendRequest(to="ops/x", message="hi"), wait=0)
    await records.update(
        record.task_id,
        lambda old: old.model_copy(update={"state": TaskState.WORKING}),
    )
    await docket.fire(f"expire:{record.task_id}")
    stored = await records.get(record.task_id)
    assert stored is not None and stored.state == TaskState.WORKING
    assert stored.status_message is None
    assert await inbox.size(key) == 0


async def test_firing_expiry_with_no_task_record_does_nothing(
    hub: Hub, docket, inbox, mail, records, service
) -> None:
    wire(docket, hub, mail)
    key = await join(service)
    record = await hub.send("alice", SendRequest(to="ops/x", message="hi"), wait=0)
    await records._store.delete(f"task:{record.task_id}")
    await docket.fire(f"expire:{record.task_id}")
    assert await records.get(record.task_id) is None
    assert await inbox.size(key) == 0


# --- Failures ---


async def test_a_failed_post_fails_the_task_with_a_fixed_text(
    hub: Hub, docket, inbox, records, service, monkeypatch
) -> None:
    key = await join(service)
    sends: list[Any] = []

    async def broken(self: Inbox, box: str, message: Any, **kw: Any) -> str:
        sends.append(box)
        raise ConnectionError("redis.example.com:6379 refused")

    monkeypatch.setattr(Inbox, "send", broken)
    with pytest.raises(ConnectionError):
        await hub.send("alice", SendRequest(to="ops/x", message="hi"), wait=0)
    assert sends == [key]
    page = await hub.list_tasks("alice", _query("ops/x"))
    [record] = page.tasks
    assert record.state == TaskState.FAILED
    assert record.status_message == "the mail couldn't be posted; send again"
    assert "example.com" not in (record.status_message or "")
    # The expiry armed before the task is cancelled with the failed send.
    assert docket.cancelled == [f"expire:{record.task_id}"]
    assert docket.timers == {}


async def test_a_failed_arm_makes_no_task_and_no_message(
    hub: Hub, docket, inbox, service, monkeypatch
) -> None:
    key = await join(service)

    def broken(*args: Any, **kwargs: Any):
        raise ConnectionError("down")

    monkeypatch.setattr(docket, "add", broken)
    with pytest.raises(ConnectionError):
        await hub.send("alice", SendRequest(to="ops/x", message="hi"), wait=0)
    assert await inbox.size(key) == 0
    assert (await hub.list_tasks("alice", _query("ops/x"))).tasks == []


async def test_a_failed_replace_fails_the_task_and_the_timer_still_ends_it(
    hub: Hub, docket, inbox, mail, records, service, monkeypatch
) -> None:
    wire(docket, hub, mail)
    key = await join(service)

    def broken(*args: Any, **kwargs: Any):
        raise ConnectionError("down")

    monkeypatch.setattr(docket, "replace", broken)
    with pytest.raises(ConnectionError):
        await hub.send("alice", SendRequest(to="ops/x", message="hi"), wait=0)
    [record] = (await hub.list_tasks("alice", _query("ops/x"))).tasks
    assert record.state == TaskState.FAILED
    assert await inbox.size(key) == 1  # a take skips it: its task is terminal
    await docket.fire(f"expire:{record.task_id}")
    assert (await records.get(record.task_id)).state == TaskState.FAILED


class Crash(BaseException):
    """A process dying: nothing in Hotline catches it."""


async def test_a_crash_after_the_record_still_ends_by_the_expiry(
    hub: Hub, docket, inbox, mail, records, service, monkeypatch
) -> None:
    wire(docket, hub, mail)
    key = await join(service)
    real = records.create

    async def create_then_die(record):
        await real(record)
        raise Crash

    monkeypatch.setattr(records, "create", create_then_die)
    with pytest.raises(Crash):
        await hub.send("alice", SendRequest(to="ops/x", message="hi"), wait=0)
    [record] = (await hub.list_tasks("alice", _query("ops/x"))).tasks
    assert record.state == TaskState.SUBMITTED
    assert await inbox.size(key) == 0
    [(armed, args)] = docket.added
    assert armed == f"expire:{record.task_id}"
    assert args == (record.task_id, key, None)
    await docket.fire(armed)
    stored = await records.get(record.task_id)
    assert stored.state == TaskState.FAILED
    assert stored.status_message == "never picked up: ops/x"


async def test_a_crash_after_the_send_still_ends_by_the_expiry(
    hub: Hub, docket, inbox, mail, records, service, monkeypatch
) -> None:
    wire(docket, hub, mail)
    key = await join(service)

    def die(*args: Any, **kwargs: Any):
        raise Crash

    monkeypatch.setattr(docket, "replace", die)
    with pytest.raises(Crash):
        await hub.send("alice", SendRequest(to="ops/x", message="hi"), wait=0)
    [record] = (await hub.list_tasks("alice", _query("ops/x"))).tasks
    assert record.state == TaskState.SUBMITTED
    assert await inbox.size(key) == 1
    await docket.fire(f"expire:{record.task_id}")
    stored = await records.get(record.task_id)
    assert stored.state == TaskState.FAILED
    assert stored.status_message == "never picked up: ops/x"
    # An id-less timer acks nothing: the message stays, for a take to skip.
    assert await inbox.size(key) == 1


async def test_a_posted_message_replaces_the_timer_with_its_id(
    hub: Hub, docket, service
) -> None:
    key = await join(service)
    record = await hub.send("alice", SendRequest(to="ops/x", message="hi"), wait=0)
    [(armed, first)] = docket.added
    assert first == (record.task_id, key, None)
    [(replaced, second)] = docket.replaced
    assert replaced == armed
    assert second[:2] == (record.task_id, key) and second[2] is not None


async def test_a_refused_send_cancels_its_armed_expiry(
    hub: Hub, docket, service
) -> None:
    await join(service)
    await hub.send("alice", SendRequest(to="ops/x", message="one"), wait=0)
    context = (await hub.list_tasks("alice", _query("ops/x"))).tasks[0].context_id
    from kubed.hotline.domain import ContextBusy

    with pytest.raises(ContextBusy):
        await hub.send(
            "alice",
            SendRequest(to="ops/x", message="two", context_id=context),
            wait=0,
        )
    armed = [k for k, _ in docket.added]
    assert len(armed) == 2
    assert docket.cancelled == [armed[1]]


# --- Reads write nothing ---


async def test_reading_an_open_name_claims_nothing_and_a_send_claims_it(
    app, hub: Hub, store, service, asked
) -> None:
    from kubed.hotline.hub import Directory

    directory = await app.resolve(Directory)
    asked.clear()
    card = await directory.card("open/ghost")
    await directory.require("open/ghost")
    assert (card.kind, card.status) == ("member", "offline")
    assert [call for call, _ in asked if call != "get" and call != "get_many"] == []
    asked.clear()
    record = await hub.send("alice", SendRequest(to="open/ghost", message="hi"), wait=0)
    assert any(call == "update" for call, _ in asked)
    assert record.box is not None
    assert await join(service, "ghost", "open") == record.box


# --- An offline member takes mail at every door ---


async def offline(service: Members) -> str:
    joined = await service.register(Registration(namespace="ops", name="x"))
    await service.leave(joined.member_key, joined.member_token)
    return joined.member_key


async def test_mcp_send_to_an_offline_member_posts_mail(
    app, hub: Hub, docket, inbox, service
) -> None:
    key = await offline(service)
    result = await app.server.call_tool(
        "send_message", {"to": "ops/x", "message": "hi", "wait_seconds": 0}
    )
    assert result.structured_content["state"] == "submitted"
    assert len(await waiting(inbox, key)) == 1


async def test_a2a_sends_to_an_offline_member_post_mail(
    app, hub: Hub, docket, inbox, service
) -> None:
    key = await offline(service)
    params = {
        "message": {
            "messageId": "m1",
            "role": "ROLE_USER",
            "parts": [{"text": "hello"}],
        },
        "configuration": {"returnImmediately": True},
    }
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as http:
        answer = await rpc(http, "SendMessage", params, path="/agents/ops/x/a2a")
        task = answer.json()["result"]["task"]
        assert task["status"]["state"] == "TASK_STATE_SUBMITTED"
        # The card of an offline member is still a 404 (A2A-5).
        card = await http.get("/agents/ops/x/.well-known/agent-card.json")
        assert card.status_code == 404
    assert len(await waiting(inbox, key)) == 1
    assert not any(k.startswith("turn:") for k, _ in docket.added)


async def test_a2a_streaming_send_to_an_offline_member_posts_mail(
    app, hub: Hub, docket, inbox, service
) -> None:
    from tests.streaming_asgi import StreamingASGITransport

    key = await offline(service)
    body = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "SendStreamingMessage",
        "params": {
            "message": {
                "messageId": "m1",
                "role": "ROLE_USER",
                "parts": [{"text": "hello"}],
            }
        },
    }
    transport = StreamingASGITransport(app.server.http_app())
    async with asyncio.timeout(ENDS):
        async with (
            httpx2.AsyncClient(transport=transport, base_url="http://test") as http,
            http.stream(
                "POST",
                "/agents/ops/x/a2a",
                json=body,
                headers={"A2A-Version": "1.0"},
            ) as stream,
        ):
            assert stream.status_code == 200
            async for line in stream.aiter_lines():
                if line.startswith("data:"):
                    assert "TASK_STATE_SUBMITTED" in line
                    break
    assert len(await waiting(inbox, key)) == 1
    assert not any(k.startswith("turn:") for k, _ in docket.added)


async def test_a_redelivered_send_posts_once(hub: Hub, docket, inbox, service) -> None:
    key = await join(service)
    request = SendRequest(to="ops/x", message="hi")
    first = await hub.accept("alice", request, task_id="tsk_aaaaaaaaaaaa")
    again = await hub.accept("alice", request, task_id="tsk_aaaaaaaaaaaa")
    assert again.record.task_id == first.record.task_id
    assert await inbox.size(key) == 1


def _query(agent: str):
    from kubed.hotline.domain import TaskQuery

    return TaskQuery(agent=agent)
