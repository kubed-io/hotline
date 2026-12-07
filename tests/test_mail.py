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
    InvalidRequest,
    MemberForbidden,
    MemberNotFound,
    Registration,
    SendRequest,
    TaskNotAcceptingInput,
    TaskNotFound,
    TaskState,
    TaskTerminal,
    UnknownAgent,
)
from kubed.hotline.hub import Hub, Mail, Members
from kubed.hotline.hub import mail as mail_module
from kubed.hotline.hub.mail import never_picked_up
from kubed.hotline.main import create_app
from kubed.hotline.mcp.tools import STILL_WORKING
from tests.a2a_client import rpc
from tests.fakes import FakeDocket, Scripted, wire
from tests.mock_backends import OpenAIMock
from tests.served import config, serving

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


async def test_firing_expiry_on_a_working_task_leaves_the_message(
    hub: Hub, docket, inbox, mail, records, service
) -> None:
    """A taken message is the member's until it acks it: the expiry never removes it
    (the final review's I1)."""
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
    assert await inbox.size(key) == 1


async def test_firing_expiry_on_a_finished_task_acks(
    hub: Hub, docket, inbox, mail, records, service
) -> None:
    wire(docket, hub, mail)
    key = await join(service)
    record = await hub.send("alice", SendRequest(to="ops/x", message="hi"), wait=0)
    await records.update(
        record.task_id,
        lambda old: old.model_copy(update={"state": TaskState.CANCELLED}),
    )
    await docket.fire(f"expire:{record.task_id}")
    assert await inbox.size(key) == 0


async def test_an_expiry_whose_write_fails_keeps_the_message(
    hub: Hub, docket, inbox, mail, records, service, monkeypatch
) -> None:
    """Ack after the compare-and-set: a failed write must not leave a submitted task
    with no message."""
    wire(docket, hub, mail)
    key = await join(service)
    record = await hub.send("alice", SendRequest(to="ops/x", message="hi"), wait=0)

    async def down(*args: Any, **kwargs: Any) -> Any:
        raise ConnectionError("store down")

    monkeypatch.setattr(records, "update", down)
    with pytest.raises(ConnectionError):
        await docket.fire(f"expire:{record.task_id}")
    assert await inbox.size(key) == 1


async def test_a_take_between_send_and_replace_is_not_undone_by_the_expiry(
    hub: Hub, docket, inbox, mail, records, service, monkeypatch
) -> None:
    """The review's I1 race: a take lands between ``Inbox.send`` and the timer's
    replace, which then re-arms an expiry carrying the id. Firing it must leave the
    taken message, so a retake after the idle time still gets it."""
    wire(docket, hub, mail)
    monkeypatch.setattr(mail_module, "RETAKE_IDLE", 0)
    key, token = await enrol(service)
    timers = mail._timers
    real = timers.replace
    taken: list[Any] = []

    async def late(*args: Any, **kwargs: Any) -> None:
        taken.extend(await mail.take(key, token))  # the racing take
        await real(*args, **kwargs)

    monkeypatch.setattr(timers, "replace", late)
    record = await mailed(hub)
    assert len(taken) == 1
    assert (await records.get(record.task_id)).state == TaskState.WORKING
    await docket.fire(f"expire:{record.task_id}")  # re-armed, with the id
    assert (await records.get(record.task_id)).state == TaskState.WORKING
    assert await inbox.size(key) == 1
    [again] = await mail.take(key, token)
    assert again["id"] == taken[0]["id"]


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
    # The backstop stays armed: with no id it is harmless on a failed task.
    assert docket.cancelled == []
    assert list(docket.timers) == [f"expire:{record.task_id}"]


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


# --- Taking, acknowledging, replying (MAIL-3, MBR-4, MBR-5) ---

STRANGER = "mbr_" + "0" * 32


async def enrol(service: Members, name: str = "x", namespace: str = "ops"):
    """A member's key and token."""
    joined = await service.register(Registration(namespace=namespace, name=name))
    return joined.member_key, joined.member_token


async def mailed(hub: Hub, text: str = "hi", to: str = "ops/x"):
    return await hub.send("alice", SendRequest(to=to, message=text), wait=0)


async def test_a_take_gives_the_message_and_starts_the_task(
    hub: Hub, docket, mail, records, service
) -> None:
    key, token = await enrol(service)
    record = await mailed(hub, "hello")
    taken = await mail.take(key, token)
    [one] = taken
    assert one["task_id"] == record.task_id
    assert one["context_id"] == record.context_id
    assert one["from"] == "alice"
    assert one["text"] == "hello"
    assert isinstance(one["id"], str)
    stored = await records.get(record.task_id)
    assert stored is not None and stored.state == TaskState.WORKING
    assert f"expire:{record.task_id}" in docket.cancelled


async def test_a_second_take_gives_nothing(hub: Hub, mail, service) -> None:
    key, token = await enrol(service)
    await mailed(hub)
    assert len(await mail.take(key, token)) == 1
    assert await mail.take(key, token) == []


async def test_an_unacked_message_comes_again_after_the_idle_time(
    hub: Hub, mail, records, service, monkeypatch
) -> None:
    monkeypatch.setattr(mail_module, "RETAKE_IDLE", 0)
    key, token = await enrol(service)
    record = await mailed(hub)
    [first] = await mail.take(key, token)
    [again] = await mail.take(key, token)
    assert again["id"] == first["id"]
    assert again["task_id"] == record.task_id
    stored = await records.get(record.task_id)
    assert stored is not None and stored.state == TaskState.WORKING


async def test_a_message_is_not_retaken_before_the_idle_time(
    hub: Hub, mail, service
) -> None:
    key, token = await enrol(service)
    await mailed(hub)
    assert len(await mail.take(key, token)) == 1
    assert mail_module.RETAKE_IDLE > 0
    assert await mail.take(key, token) == []


async def test_an_acked_message_does_not_come_back(
    hub: Hub, mail, inbox, service, monkeypatch
) -> None:
    monkeypatch.setattr(mail_module, "RETAKE_IDLE", 0)
    key, token = await enrol(service)
    await mailed(hub)
    [one] = await mail.take(key, token)
    assert await mail.ack(key, token, [one["id"]]) == 1
    assert await mail.take(key, token) == []
    assert await inbox.size(key) == 0


async def test_a_take_acks_and_skips_a_message_whose_task_is_terminal(
    hub: Hub, mail, inbox, records, service
) -> None:
    key, token = await enrol(service)
    done = await mailed(hub, "one")
    await records.update(
        done.task_id,
        lambda old: old.model_copy(update={"state": TaskState.CANCELLED}),
    )
    assert await mail.take(key, token) == []
    assert await inbox.size(key) == 0
    stored = await records.get(done.task_id)
    assert stored is not None and stored.state == TaskState.CANCELLED


async def test_a_take_skips_the_terminal_and_gives_the_rest(
    hub: Hub, mail, inbox, records, service
) -> None:
    key, token = await enrol(service)
    dead = await mailed(hub, "dead")
    await records.update(
        dead.task_id,
        lambda old: old.model_copy(update={"state": TaskState.FAILED}),
    )
    other = await hub.send("bob", SendRequest(to="ops/x", message="alive"), wait=0)
    taken = await mail.take(key, token)
    assert [t["task_id"] for t in taken] == [other.task_id]
    assert await inbox.size(key) == 1


async def test_a_take_skips_a_message_whose_task_is_gone(
    hub: Hub, mail, inbox, records, service
) -> None:
    key, token = await enrol(service)
    record = await mailed(hub)
    await records._store.delete(f"task:{record.task_id}")
    assert await mail.take(key, token) == []
    assert await inbox.size(key) == 0


async def test_a_take_waits_no_longer_than_max_wait(
    app_short, service_short, mail_short
) -> None:
    key, token = await enrol(service_short)
    async with asyncio.timeout(ENDS):
        taken = await mail_short.take(key, token, wait=3600)
    assert taken == []


@pytest.fixture
def app_short(state):
    return state(members={"undelivered_ttl": TTL}, default_wait=0.05, max_wait=0.2)


@pytest.fixture
async def service_short(app_short) -> Members:
    return await app_short.resolve(Members)


@pytest.fixture
async def mail_short(app_short) -> Mail:
    return await app_short.resolve(Mail)


async def test_a_take_honours_count(hub: Hub, mail, service) -> None:
    key, token = await enrol(service)
    for n in range(3):
        await hub.send("c" + str(n), SendRequest(to="ops/x", message=str(n)), wait=0)
    assert len(await mail.take(key, token, count=2)) == 2
    assert len(await mail.take(key, token, count=2)) == 1


@pytest.mark.parametrize(
    "arguments",
    [
        {"count": 0},
        {"count": -1},
        {"count": True},
        {"count": 1.5},
        {"count": "2"},
        {"wait": -1},
        {"wait": True},
        {"wait": float("nan")},
        {"wait": float("inf")},
        {"wait": "1"},
    ],
)
async def test_a_take_with_bad_arguments_is_invalid_before_any_store_call(
    mail, service, arguments, monkeypatch
) -> None:
    key, token = await enrol(service)

    async def touched(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a bad take reads nothing")

    monkeypatch.setattr(mail._members, "authorise", touched)
    monkeypatch.setattr(mail._inbox, "take", touched)
    monkeypatch.setattr(mail._inbox, "retake", touched)
    with pytest.raises(InvalidRequest):
        await mail.take(key, token, **arguments)


async def test_a_retake_cancels_the_expiry_a_first_take_failed_to(
    hub: Hub, docket, mail, service, monkeypatch
) -> None:
    wire(docket, hub, mail)
    monkeypatch.setattr(mail_module, "RETAKE_IDLE", 0)
    key, token = await enrol(service)
    record = await mailed(hub)
    timers = mail._timers
    real = timers.cancel
    calls = 0

    async def flaky(task_id: str) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("docket down")
        await real(task_id)

    monkeypatch.setattr(timers, "cancel", flaky)
    [first] = await mail.take(key, token)
    assert f"expire:{record.task_id}" in docket.timers  # the cancel failed
    [again] = await mail.take(key, token)
    assert again["id"] == first["id"]
    assert calls == 2
    assert f"expire:{record.task_id}" not in docket.timers
    with pytest.raises(KeyError):
        await docket.fire(f"expire:{record.task_id}")


async def test_a_failure_mid_batch_loses_nothing(
    hub: Hub, mail, inbox, records, service, monkeypatch
) -> None:
    monkeypatch.setattr(mail_module, "RETAKE_IDLE", 0)
    key, token = await enrol(service)
    sent = [
        await hub.send(f"c{n}", SendRequest(to="ops/x", message=str(n)), wait=0)
        for n in range(3)
    ]
    real = records.update
    calls = 0

    async def failing(task_id: str, change: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("store down")
        return await real(task_id, change)

    monkeypatch.setattr(records, "update", failing)
    with pytest.raises(RuntimeError):
        await mail.take(key, token)
    monkeypatch.setattr(records, "update", real)
    again = await mail.take(key, token)
    assert sorted(m["task_id"] for m in again) == sorted(r.task_id for r in sent)
    for r in sent:
        stored = await records.get(r.task_id)
        assert stored is not None and stored.state == TaskState.WORKING
    assert await inbox.size(key) == 3


async def test_skipped_messages_do_not_extend_the_wait(
    app_short, service_short, mail_short
) -> None:
    key, token = await enrol(service_short)
    inbox = await app_short.resolve(Inbox)
    for n in range(3):
        await inbox.send(
            key,
            {"task_id": f"tsk_gone{n}", "context_id": "c", "from": "a", "text": "x"},
        )
    loop = asyncio.get_running_loop()
    started = loop.time()
    taken = await mail_short.take(key, token, wait=3600)
    assert taken == []
    assert loop.time() - started < 5


# --- Authorisation ---


async def test_a_take_with_a_wrong_token_is_forbidden(
    hub: Hub, mail, inbox, service
) -> None:
    key, _ = await enrol(service)
    await mailed(hub)
    for token in ("wrong", None):
        with pytest.raises(MemberForbidden):
            await mail.take(key, token)
        with pytest.raises(MemberForbidden):
            await mail.ack(key, token, [])
        with pytest.raises(MemberForbidden):
            await mail.reply(key, token, "tsk_x", "hi")
    assert await inbox.size(key) == 1


async def test_an_unknown_key_is_not_found_and_makes_no_box(mail, inbox, store) -> None:
    for key in (STRANGER, "nonsense"):
        with pytest.raises(MemberNotFound):
            await mail.take(key, "t")
        with pytest.raises(MemberNotFound):
            await mail.ack(key, "t", [])
        with pytest.raises(MemberNotFound):
            await mail.reply(key, "t", "tsk_x", "hi")
    assert await inbox.size(STRANGER) == 0
    assert [k async for k in store.keys("inbox:")] == []


async def test_an_open_key_nobody_joined_yet_cannot_be_taken(hub: Hub, mail) -> None:
    record = await hub.send("alice", SendRequest(to="open/ghost", message="hi"), wait=0)
    assert record.box is not None
    with pytest.raises(MemberNotFound):
        await mail.take(record.box, "t")


# --- Acknowledging ---


async def test_ack_counts_what_it_removed(hub: Hub, mail, inbox, service) -> None:
    key, token = await enrol(service)
    await mailed(hub)
    [one] = await mail.take(key, token)
    assert await mail.ack(key, token, [one["id"]]) == 1
    assert await mail.ack(key, token, [one["id"]]) == 0
    assert await mail.ack(key, token, []) == 0


async def test_ack_of_a_malformed_id_is_invalid(mail, service) -> None:
    key, token = await enrol(service)
    with pytest.raises(InvalidRequest) as seen:
        await mail.ack(key, token, ["not an id"])
    assert "not an id" not in str(seen.value)


async def test_ack_touches_only_the_members_own_box(
    hub: Hub, mail, inbox, service
) -> None:
    key, token = await enrol(service)
    other, other_token = await enrol(service, "y")
    await mailed(hub, to="ops/y")
    [one] = await mail.take(other, other_token)
    assert await mail.ack(key, token, [one["id"]]) == 0
    assert await inbox.size(other) == 1


# --- Replying ---


async def test_the_boxs_member_completes_the_task_with_its_reply(
    hub: Hub, mail, docket, records, service
) -> None:
    key, token = await enrol(service)
    record = await mailed(hub)
    await mail.take(key, token)
    await mail.reply(key, token, record.task_id, "done it")
    seen = await hub.wait("alice", record.task_id, timeout=ENDS)
    assert seen.state == TaskState.COMPLETED
    [*_, last] = seen.messages
    assert last.role == "agent"
    assert last.parts[0].text == "done it"
    assert seen.pending_inputs == []
    assert seen.runner_key is None


async def test_a_reply_shows_in_the_senders_mcp_and_a2a_views(
    app, hub: Hub, docket, mail, service
) -> None:
    key, token = await enrol(service)
    sent = await app.server.call_tool(
        "send_message", {"to": "ops/x", "message": "q", "wait_seconds": 0.05}
    )
    task_id = sent.structured_content["task_id"]
    [one] = await mail.take(key, token)
    assert one["task_id"] == task_id
    await mail.reply(key, token, task_id, "the answer")
    result = await app.server.call_tool("get_task", {"task_id": task_id})
    assert result.structured_content["state"] == "completed"
    assert "the answer" in str(result.structured_content)
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as http:
        message = {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": "q2"}]}
        a2a = await rpc(
            http,
            "SendMessage",
            {"message": message, "configuration": {"returnImmediately": True}},
            path="/agents/ops/x/a2a",
        )
        a2a_id = a2a.json()["result"]["task"]["id"]
        [two] = await mail.take(key, token)
        await mail.reply(key, token, two["task_id"], "a2a answer")
        got = await rpc(http, "GetTask", {"id": a2a_id}, path="/agents/ops/x/a2a")
    task = got.json()["result"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert "a2a answer" in str(task)


async def test_another_member_replies_to_nothing_of_the_others(
    hub: Hub, mail, records, service
) -> None:
    await enrol(service)
    other, other_token = await enrol(service, "y")
    record = await mailed(hub)
    with pytest.raises(TaskNotFound) as seen:
        await mail.reply(other, other_token, record.task_id, "mine")
    assert record.task_id not in str(seen.value)
    stored = await records.get(record.task_id)
    assert stored is not None and stored.state == TaskState.SUBMITTED


async def test_a_reply_to_no_mail_task_is_not_found(
    hub: Hub, mail, docket, scripted: Scripted, service
) -> None:
    from tests.fakes import completed

    wire(docket, hub)
    scripted.results = [completed("hi")]
    key, token = await enrol(service)
    backend = await hub.send("alice", SendRequest(to="assistant", message="x"), wait=5)
    with pytest.raises(TaskNotFound):
        await mail.reply(key, token, backend.task_id, "hi")
    with pytest.raises(TaskNotFound):
        await mail.reply(key, token, "tsk_nothing", "hi")
    with pytest.raises(TaskNotFound):
        await mail.reply(key, token, "../x", "hi")


async def test_a_reply_to_a_terminal_task_is_refused(
    hub: Hub, mail, docket, records, service
) -> None:
    key, token = await enrol(service)
    record = await mailed(hub)
    await mail.reply(key, token, record.task_id, "once")
    with pytest.raises(TaskTerminal):
        await mail.reply(key, token, record.task_id, "twice")
    stored = await records.get(record.task_id)
    assert stored is not None
    assert [m.parts[0].text for m in stored.messages if m.role == "agent"] == ["once"]


async def test_a_reply_to_a_never_taken_task_completes_it(
    hub: Hub, mail, docket, inbox, records, service
) -> None:
    key, token = await enrol(service)
    record = await mailed(hub)
    await mail.reply(key, token, record.task_id, "straight away")
    stored = await records.get(record.task_id)
    assert stored is not None and stored.state == TaskState.COMPLETED
    assert f"expire:{record.task_id}" in docket.cancelled


async def test_a_blank_reply_is_invalid(hub: Hub, mail, records, service) -> None:
    key, token = await enrol(service)
    record = await mailed(hub)
    for text in ("", "  \n"):
        with pytest.raises(InvalidRequest):
            await mail.reply(key, token, record.task_id, text)
    stored = await records.get(record.task_id)
    assert stored is not None and stored.state == TaskState.SUBMITTED


async def test_a_reply_wakes_a_waiting_sender(hub: Hub, mail, service) -> None:
    key, token = await enrol(service)
    waiter = asyncio.ensure_future(
        hub.send("alice", SendRequest(to="ops/x", message="hi"), wait=ENDS)
    )
    [one] = await _taken(mail, key, token)
    await mail.reply(key, token, one["task_id"], "ok")
    async with asyncio.timeout(ENDS):
        record = await waiter
    assert record.state == TaskState.COMPLETED


async def _taken(mail: Mail, key: str, token: str) -> list[dict]:
    async with asyncio.timeout(ENDS):
        while not (taken := await mail.take(key, token)):
            await asyncio.sleep(0.001)
    return taken


# --- A follow-up to a mail task ---


async def test_a_follow_up_to_a_mail_task_is_refused_then_terminal(
    hub: Hub, mail, service
) -> None:
    key, token = await enrol(service)
    record = await mailed(hub)
    follow = SendRequest(to="ops/x", message="more", task_id=record.task_id)
    with pytest.raises(TaskNotAcceptingInput) as seen:
        await hub.send("alice", follow, wait=0)
    assert not isinstance(seen.value, TaskTerminal)
    await mail.reply(key, token, record.task_id, "done")
    with pytest.raises(TaskTerminal):
        await hub.send("alice", follow, wait=0)


# --- Races ---


@pytest.mark.parametrize("round_", range(6))
async def test_a_take_a_reply_and_an_expiry_end_in_one_terminal_state(
    hub: Hub, docket, mail, inbox, records, service, racy, round_
) -> None:
    wire(docket, hub, mail)
    key, token = await enrol(service)
    record = await mailed(hub)
    results = await asyncio.gather(
        mail.take(key, token),
        mail.reply(key, token, record.task_id, "r"),
        docket.fire(f"expire:{record.task_id}"),
        return_exceptions=True,
    )
    stored = await records.get(record.task_id)
    assert stored is not None
    reply = results[1]
    if stored.state == TaskState.COMPLETED:
        assert reply is None
        assert stored.status_message is None
    else:
        assert stored.state == TaskState.FAILED
        assert stored.status_message == never_picked_up("ops/x")
        assert isinstance(reply, TaskTerminal)
        assert not any(m.role == "agent" for m in stored.messages)
    assert not isinstance(results[0], BaseException)
    assert results[2] is None


@pytest.mark.parametrize("round_", range(6))
async def test_two_replies_race_to_one_completion(
    hub: Hub, mail, records, service, racy, round_
) -> None:
    key, token = await enrol(service)
    record = await mailed(hub)
    results = await asyncio.gather(
        mail.reply(key, token, record.task_id, "a"),
        mail.reply(key, token, record.task_id, "b"),
        return_exceptions=True,
    )
    assert sorted(type(r).__name__ for r in results) == ["NoneType", "TaskTerminal"]
    stored = await records.get(record.task_id)
    assert stored is not None and stored.state == TaskState.COMPLETED
    assert len([m for m in stored.messages if m.role == "agent"]) == 1


# --- End to end ---


async def test_an_a2a_sender_waits_for_the_members_reply(engine) -> None:
    app = create_app(
        config(
            engine,
        )
        | {"members": {"undelivered_ttl": TTL}}
    )
    service = await app.resolve(Members)
    mail = await app.resolve(Mail)
    key, token = await enrol(service)
    async with serving(app, OpenAIMock()) as served:
        sent = asyncio.ensure_future(
            rpc(
                served.http,
                "SendMessage",
                {
                    "message": {
                        "messageId": "m1",
                        "role": "ROLE_USER",
                        "parts": [{"text": "ping"}],
                    }
                },
                path="/agents/ops/x/a2a",
            )
        )
        [one] = await _taken(mail, key, token)
        assert one["text"] == "ping"
        await mail.ack(key, token, [one["id"]])
        await mail.reply(key, token, one["task_id"], "pong")
        async with asyncio.timeout(ENDS):
            answer = await sent
    task = answer.json()["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert "pong" in str(task)


# --- The final review's rulings ---


async def test_a_member_that_has_left_cannot_take_ack_or_reply(
    hub: Hub, mail, inbox, records, service
) -> None:
    key, token = await enrol(service)
    record = await mailed(hub)
    await service.leave(key, token)
    with pytest.raises(MemberForbidden) as seen:
        await mail.take(key, token)
    assert str(seen.value) == "the member has left"
    with pytest.raises(MemberForbidden):
        await mail.ack(key, token, [])
    with pytest.raises(MemberForbidden):
        await mail.reply(key, token, record.task_id, "hi")
    assert await inbox.size(key) == 1
    stored = await records.get(record.task_id)
    assert stored is not None and stored.state == TaskState.SUBMITTED


async def test_a_take_with_a_huge_count_is_invalid(mail, service) -> None:
    key, token = await enrol(service)
    with pytest.raises(InvalidRequest):
        await mail.take(key, token, count=10**30)
    with pytest.raises(InvalidRequest):
        await mail.take(key, token, count=1001)


async def test_a_take_with_a_huge_wait_is_invalid(mail, service) -> None:
    key, token = await enrol(service)
    with pytest.raises(InvalidRequest):
        await mail.take(key, token, wait=10**400)


async def test_a_cleanup_failure_does_not_swallow_a_cancellation(
    hub: Hub, docket, service, monkeypatch
) -> None:
    await join(service)

    async def cancelled(*args: Any, **kwargs: Any) -> Any:
        raise asyncio.CancelledError

    async def down(*args: Any, **kwargs: Any) -> Any:
        raise ConnectionError("store down")

    monkeypatch.setattr(hub, "_open", cancelled)
    monkeypatch.setattr(hub._records, "get", down)
    with pytest.raises(asyncio.CancelledError):
        await hub.accept("alice", SendRequest(to="ops/x", message="hi"))


async def test_mail_timers_cancel_says_nothing_without_a_docket(app) -> None:
    from kubed.mcp.tasks import Docket

    from kubed.hotline.hub import MailTimers

    # Outside a serving app, Docket doesn't resolve: there are no timers here.
    await MailTimers(lambda: app.resolve(Docket)).cancel("tsk_x")

    async def broken() -> Any:
        raise ConnectionError("down")

    with pytest.raises(ConnectionError):
        await MailTimers(broken).cancel("tsk_x")
