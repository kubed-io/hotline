"""Posting mail: a send to a member is a task and a message in its box, and a timer
that fails the task if nobody answers it (MAIL-3 to MAIL-5, MAIL-16's ``expire:``).
The task waits ``answer_timeout``, the message ``message_ttl``: two lifetimes."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from fastmcp import Client
from fastmcp_tasks.client import call_tool_task
from kubed.mcp.queue import Inbox

from kubed.hotline.domain import (
    DEFAULT_TENANT,
    InvalidRequest,
    MemberForbidden,
    MemberNotFound,
    Registration,
    SendRequest,
    TaskNotAcceptingInput,
    TaskState,
    TaskTerminal,
    UnknownAgent,
)
from kubed.hotline.hub import Hub, Mail, Members
from kubed.hotline.hub import mail as mail_module
from kubed.hotline.hub.mail import expire_key, no_answer
from kubed.hotline.hub.member_records import box_name
from kubed.hotline.hub.wakes import Wakes
from kubed.hotline.main import create_app
from kubed.hotline.mcp.tools import STILL_WORKING
from tests.a2a_client import rpc
from tests.fakes import FakeDocket, Scripted, wire
from tests.mock_backends import OpenAIMock
from tests.served import config, serving

pytestmark = pytest.mark.unit

TTL = 120  # members.message_ttl
ANSWER = 60  # members.answer_timeout
ENDS = 5.0


@pytest.fixture
def app(state):
    """Mail to ``ops`` needs a joined member; ``open`` is an open namespace."""
    return state(
        members={
            "message_ttl": TTL,
            "answer_timeout": ANSWER,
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
    joined = await service.register(
        DEFAULT_TENANT, Registration(namespace=namespace, name=name)
    )
    return joined.member_key


async def waiting(inbox: Inbox, box: str) -> list[Any]:
    """What the box holds, taken by a reader of the test's own (never acked)."""
    named = box_name(DEFAULT_TENANT, box)
    return [m for _, m in await inbox.take(named, reader="the-test", count=100)]


def mail_ids(docket: FakeDocket) -> list[str]:
    return [key for key, _ in docket.added if ":expire:" in key]


# --- Posting ---


async def test_a_send_to_an_online_member_is_mail(
    hub: Hub, docket, inbox, records, service
) -> None:
    key = await join(service)
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hello"), wait=0
    )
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
    assert [k for k, _ in docket.added] == [expire_key(DEFAULT_TENANT, record.task_id)]
    assert docket.added[0][1] == (DEFAULT_TENANT, record.task_id, key)
    assert not any(":expire:" in k for k, _ in docket.replaced)
    assert not any(":turn:" in k for k, _ in docket.added)
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None and stored.state == TaskState.SUBMITTED


async def test_the_expiry_is_scheduled_at_answer_timeout(
    hub: Hub, docket, service
) -> None:
    await join(service)
    before = datetime.now(UTC)
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"), wait=0
    )
    after = datetime.now(UTC)
    when = docket.whens[expire_key(DEFAULT_TENANT, record.task_id)]
    assert when.tzinfo is not None
    assert before + timedelta(seconds=ANSWER) <= when
    assert when <= after + timedelta(seconds=ANSWER)


async def test_the_message_is_sent_with_message_ttl(
    hub: Hub, service, monkeypatch
) -> None:
    """The box's expiry and the message's own age are both ``message_ttl``."""
    await join(service)
    seen: list[Any] = []
    real = Inbox.send

    async def spy(self: Inbox, box: str, message: Any, **kw: Any) -> str:
        seen.append((kw.get("ttl"), kw.get("max_age")))
        return await real(self, box, message, **kw)

    monkeypatch.setattr(Inbox, "send", spy)
    await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"), wait=0
    )
    assert seen == [(TTL, TTL)]


@pytest.fixture
def app_brief(state):
    return state(members={"message_ttl": 1, "answer_timeout": 1})


async def test_a_message_leaves_its_box_after_message_ttl(
    app_brief, scripted, docket
) -> None:
    from kubed.mcp.tasks import Docket

    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app_brief.override(OpenAIResponsesBackend, scripted)
    app_brief.override(Docket, docket)
    hub = await app_brief.resolve(Hub)
    key = await join(await app_brief.resolve(Members))
    inbox = await app_brief.resolve(Inbox)
    await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"), wait=0
    )
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1
    await asyncio.sleep(2.5)
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 0


async def test_a_message_older_than_message_ttl_is_not_taken_from_a_busy_box(
    app_brief, scripted, docket
) -> None:
    """MAIL-5: a later send keeps the box alive, but not an older message in it."""
    from kubed.mcp.tasks import Docket

    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app_brief.override(OpenAIResponsesBackend, scripted)
    app_brief.override(Docket, docket)
    hub = await app_brief.resolve(Hub)
    key = await join(await app_brief.resolve(Members))
    inbox = await app_brief.resolve(Inbox)
    await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="old"), wait=0
    )
    await asyncio.sleep(1.2)
    await hub.send(
        DEFAULT_TENANT, "bob", SendRequest(to="ops/x", message="new"), wait=0
    )
    assert [m["text"] for m in await waiting(inbox, key)] == ["new"]


async def test_a_send_to_an_offline_member_is_mail(
    hub: Hub, docket, inbox, service
) -> None:
    joined = await service.register(
        DEFAULT_TENANT, Registration(namespace="ops", name="x")
    )
    await service.leave(DEFAULT_TENANT, joined.member_key, joined.member_token)
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"), wait=0
    )
    assert record.state == TaskState.SUBMITTED
    assert record.box == joined.member_key
    assert len(await waiting(inbox, joined.member_key)) == 1
    assert mail_ids(docket) == [expire_key(DEFAULT_TENANT, record.task_id)]


async def test_a_send_to_an_open_name_nobody_holds_is_mail(
    hub: Hub, docket, inbox, service
) -> None:
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="open/ghost", message="hi"), wait=0
    )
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
    assert mail_ids(docket) == [expire_key(DEFAULT_TENANT, record.task_id)]
    # The later join of that name takes the box (MAIL-6).
    assert await join(service, "ghost", "open") == record.box


async def test_the_message_joins_the_text_parts_of_the_send(
    hub: Hub, inbox, service
) -> None:
    key = await join(service)
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="a\nb"), wait=0
    )
    [sent] = await waiting(inbox, key)
    assert sent["text"] == "a\nb"
    assert record.box == key


async def test_a_send_with_a_context_keeps_it(hub: Hub, inbox, service) -> None:
    key = await join(service)
    first = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="one"), wait=0
    )
    [sent] = await waiting(inbox, key)
    assert sent["context_id"] == first.context_id


# --- Refusals ---


async def test_a_send_to_a_name_with_no_box_is_unknown(
    hub: Hub, docket, records
) -> None:
    with pytest.raises(UnknownAgent):
        await hub.send(
            DEFAULT_TENANT, "alice", SendRequest(to="ops/nobody", message="hi"), wait=0
        )
    with pytest.raises(UnknownAgent):
        # ``registered`` is the default mode: no box without a member.
        await hub.send(
            DEFAULT_TENANT, "alice", SendRequest(to="elsewhere/x", message="hi"), wait=0
        )
    assert docket.added == []


async def test_a_send_to_a_configured_agent_still_runs_its_backend(
    hub: Hub, docket, scripted: Scripted, inbox
) -> None:
    from tests.fakes import completed

    wire(docket, hub)
    scripted.results = [completed("hi")]
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="assistant", message="hi"), wait=5
    )
    assert record.state == TaskState.COMPLETED
    assert record.box is None
    assert scripted.sent == ["hi"]
    assert [k for k, _ in docket.added] == [f"t:default:turn:{record.task_id}:1"]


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
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="assistant", message="hi"), wait=5
    )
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
    assert not any(":turn:" in k for k, _ in docket.added)


async def test_mcp_path_a_waits_bounded_and_runs_no_turn(
    app, hub: Hub, docket, inbox, service, scripted: Scripted, monkeypatch
) -> None:
    from kubed.hotline.hub import Turns

    async def enqueue(self: Turns, *args: Any) -> str:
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
    assert not any(":turn:" in k for k, _ in docket.added)


# --- Expiry: a task waits answer_timeout, and never takes its message ---


async def test_firing_expiry_fails_a_submitted_task_and_keeps_the_message(
    hub: Hub, docket, inbox, mail, records, service
) -> None:
    # Changed: the expiry used to ack the message and say "never picked up".
    wire(docket, hub, mail)
    key = await join(service)
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"), wait=0
    )
    await docket.fire(expire_key(DEFAULT_TENANT, record.task_id))
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert stored.state == TaskState.FAILED
    assert stored.status_message == "no answer from ops/x"
    assert stored.status_message == no_answer(record.agent)
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1


async def test_the_expiry_names_a_default_namespace_member_bare(
    hub: Hub, docket, mail, records, service
) -> None:
    wire(docket, hub, mail)
    await join(service, "x", "default")
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="x", message="hi"), wait=0
    )
    await docket.fire(expire_key(DEFAULT_TENANT, record.task_id))
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None and stored.status_message == "no answer from x"


async def test_firing_expiry_on_a_working_task_fails_it_and_keeps_the_message(
    hub: Hub, docket, inbox, mail, records, service
) -> None:
    """Changed: a taken, unanswered task used to be left working. Now it fails, and
    the message stays for its member to ack."""
    wire(docket, hub, mail)
    key, token = await enrol(service)
    record = await mailed(hub)
    [taken] = await mail.take(DEFAULT_TENANT, key, token)
    assert (
        await records.get(DEFAULT_TENANT, record.task_id)
    ).state == TaskState.WORKING
    await docket.fire(expire_key(DEFAULT_TENANT, record.task_id))
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None and stored.state == TaskState.FAILED
    assert stored.status_message == "no answer from ops/x"
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1
    assert await mail.ack(DEFAULT_TENANT, key, token, [taken["id"]]) == 1


async def test_an_expired_task_leaves_its_message_to_be_taken_later(
    hub: Hub, docket, inbox, mail, records, service
) -> None:
    """The IDE may be closed for hours: the inbox drains after the task failed."""
    wire(docket, hub, mail)
    key, token = await enrol(service)
    record = await mailed(hub, "still here")
    await docket.fire(expire_key(DEFAULT_TENANT, record.task_id))
    [taken] = await mail.take(DEFAULT_TENANT, key, token)
    assert taken["task_id"] == record.task_id
    assert taken["text"] == "still here"
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None and stored.state == TaskState.FAILED


async def test_firing_expiry_on_a_finished_task_changes_nothing(
    hub: Hub, docket, inbox, mail, records, service
) -> None:
    # Changed: it used to ack the message of a finished task.
    wire(docket, hub, mail)
    key = await join(service)
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"), wait=0
    )
    await records.update(
        DEFAULT_TENANT,
        record.task_id,
        lambda old: old.model_copy(update={"state": TaskState.CANCELLED}),
    )
    await docket.fire(expire_key(DEFAULT_TENANT, record.task_id))
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None and stored.state == TaskState.CANCELLED
    assert stored.status_message is None
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1


async def test_an_expiry_whose_write_fails_raises_and_keeps_the_message(
    hub: Hub, docket, inbox, mail, records, service, monkeypatch
) -> None:
    wire(docket, hub, mail)
    key = await join(service)
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"), wait=0
    )

    async def down(*args: Any, **kwargs: Any) -> Any:
        raise ConnectionError("store down")

    monkeypatch.setattr(records, "update", down)
    with pytest.raises(ConnectionError):
        await docket.fire(expire_key(DEFAULT_TENANT, record.task_id))
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1


async def test_firing_expiry_with_no_task_record_does_nothing(
    hub: Hub, docket, inbox, mail, records, service
) -> None:
    wire(docket, hub, mail)
    key = await join(service)
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"), wait=0
    )
    await records._store.delete(f"t:default:task:{record.task_id}")
    await docket.fire(expire_key(DEFAULT_TENANT, record.task_id))
    assert await records.get(DEFAULT_TENANT, record.task_id) is None
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1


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
        await hub.send(
            DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"), wait=0
        )
    assert sends == [box_name(DEFAULT_TENANT, key)]
    page = await hub.list_tasks(DEFAULT_TENANT, "alice", _query("ops/x"))
    [record] = page.tasks
    assert record.state == TaskState.FAILED
    assert record.status_message == "the mail couldn't be posted; send again"
    assert "example.com" not in (record.status_message or "")
    # The timer stays armed: it finds the task failed and leaves it be.
    assert docket.cancelled == []
    assert [k for k in docket.timers if ":expire:" in k] == [
        expire_key(DEFAULT_TENANT, record.task_id)
    ]


async def test_a_failed_arm_makes_no_task_and_no_message(
    hub: Hub, docket, inbox, service, monkeypatch
) -> None:
    key = await join(service)

    def broken(*args: Any, **kwargs: Any):
        raise ConnectionError("down")

    monkeypatch.setattr(docket, "add", broken)
    with pytest.raises(ConnectionError):
        await hub.send(
            DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"), wait=0
        )
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 0
    assert (await hub.list_tasks(DEFAULT_TENANT, "alice", _query("ops/x"))).tasks == []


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
        await hub.send(
            DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"), wait=0
        )
    [record] = (await hub.list_tasks(DEFAULT_TENANT, "alice", _query("ops/x"))).tasks
    assert record.state == TaskState.SUBMITTED
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 0
    [(armed, args)] = docket.added
    assert armed == expire_key(DEFAULT_TENANT, record.task_id)
    assert args == (DEFAULT_TENANT, record.task_id, key)
    await docket.fire(armed)
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored.state == TaskState.FAILED
    assert stored.status_message == "no answer from ops/x"


async def test_a_crash_after_the_send_still_ends_by_the_expiry(
    hub: Hub, docket, inbox, mail, records, service, monkeypatch
) -> None:
    wire(docket, hub, mail)
    key = await join(service)
    real = Inbox.send

    async def send_then_die(self: Inbox, box: str, message: Any, **kw: Any) -> str:
        await real(self, box, message, **kw)
        raise Crash

    monkeypatch.setattr(Inbox, "send", send_then_die)
    with pytest.raises(Crash):
        await hub.send(
            DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"), wait=0
        )
    [record] = (await hub.list_tasks(DEFAULT_TENANT, "alice", _query("ops/x"))).tasks
    assert record.state == TaskState.SUBMITTED
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1
    await docket.fire(expire_key(DEFAULT_TENANT, record.task_id))
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored.state == TaskState.FAILED
    assert stored.status_message == "no answer from ops/x"
    # The expiry never removes a message: it stays for a take.
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1


async def test_the_timer_is_armed_before_the_record_and_the_send(
    hub: Hub, docket, records, service, monkeypatch
) -> None:
    await join(service)
    order: list[str] = []
    real_add, real_create, real_send = docket.add, records.create, Inbox.send

    def add(*args: Any, **kwargs: Any):
        order.append("arm")
        return real_add(*args, **kwargs)

    async def create(record):
        order.append("record")
        return await real_create(record)

    async def send(self: Inbox, box: str, message: Any, **kw: Any) -> str:
        order.append("send")
        return await real_send(self, box, message, **kw)

    monkeypatch.setattr(docket, "add", add)
    monkeypatch.setattr(records, "create", create)
    monkeypatch.setattr(Inbox, "send", send)
    await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"), wait=0
    )
    assert order == ["arm", "record", "send"]


async def test_a_send_refused_for_its_context_arms_no_expiry(
    hub: Hub, docket, service
) -> None:
    await join(service)
    from kubed.hotline.domain import ContextNotFound

    with pytest.raises(ContextNotFound):
        await hub.send(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="ops/x", message="two", context_id="ctx_nobody"),
            wait=0,
        )
    # Refused by the read-only check, before a timer is armed or anything ended.
    assert docket.added == []
    assert docket.cancelled == []


# --- Reads write nothing ---


async def test_reading_an_open_name_claims_nothing_and_a_send_claims_it(
    app, hub: Hub, store, service, asked
) -> None:
    from kubed.hotline.hub import Directory

    directory = await app.resolve(Directory)
    asked.clear()
    card = await directory.card(DEFAULT_TENANT, "open/ghost")
    await directory.require(DEFAULT_TENANT, "open/ghost")
    assert (card.kind, card.status) == ("member", "offline")
    assert [call for call, _ in asked if call != "get" and call != "get_many"] == []
    asked.clear()
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="open/ghost", message="hi"), wait=0
    )
    assert any(call == "update" for call, _ in asked)
    assert record.box is not None
    assert await join(service, "ghost", "open") == record.box


# --- An offline member takes mail at every door ---


async def offline(service: Members) -> str:
    joined = await service.register(
        DEFAULT_TENANT, Registration(namespace="ops", name="x")
    )
    await service.leave(DEFAULT_TENANT, joined.member_key, joined.member_token)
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
    assert not any(":turn:" in k for k, _ in docket.added)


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
    assert not any(":turn:" in k for k, _ in docket.added)


async def test_a_redelivered_send_posts_once(hub: Hub, docket, inbox, service) -> None:
    key = await join(service)
    request = SendRequest(to="ops/x", message="hi")
    first = await hub.accept(
        DEFAULT_TENANT, "alice", request, task_id="tsk_aaaaaaaaaaaa"
    )
    again = await hub.accept(
        DEFAULT_TENANT, "alice", request, task_id="tsk_aaaaaaaaaaaa"
    )
    assert again.record.task_id == first.record.task_id
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1


def _query(agent: str):
    from kubed.hotline.domain import TaskQuery

    return TaskQuery(agent=agent)


# --- Taking and acknowledging (MAIL-3, MBR-4) ---

STRANGER = "mbr_" + "0" * 32


async def enrol(service: Members, name: str = "x", namespace: str = "ops"):
    """A member's key and token."""
    joined = await service.register(
        DEFAULT_TENANT, Registration(namespace=namespace, name=name)
    )
    return joined.member_key, joined.member_token


async def mailed(hub: Hub, text: str = "hi", to: str = "ops/x"):
    return await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to=to, message=text), wait=0
    )


async def test_a_take_gives_the_message_and_starts_the_task(
    hub: Hub, docket, mail, records, service
) -> None:
    key, token = await enrol(service)
    record = await mailed(hub, "hello")
    taken = await mail.take(DEFAULT_TENANT, key, token)
    [one] = taken
    assert one["task_id"] == record.task_id
    assert one["context_id"] == record.context_id
    assert one["from"] == "alice"
    assert one["text"] == "hello"
    assert isinstance(one["id"], str)
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None and stored.state == TaskState.WORKING
    assert (
        expire_key(DEFAULT_TENANT, record.task_id) in docket.timers
    )  # taking isn't answering
    assert docket.cancelled == []


async def test_a_second_take_gives_nothing(hub: Hub, mail, service) -> None:
    key, token = await enrol(service)
    await mailed(hub)
    assert len(await mail.take(DEFAULT_TENANT, key, token)) == 1
    assert await mail.take(DEFAULT_TENANT, key, token) == []


async def test_an_unacked_message_comes_again_after_the_idle_time(
    hub: Hub, mail, records, service, monkeypatch
) -> None:
    monkeypatch.setattr(mail_module, "RETAKE_IDLE", 0)
    key, token = await enrol(service)
    record = await mailed(hub)
    [first] = await mail.take(DEFAULT_TENANT, key, token)
    [again] = await mail.take(DEFAULT_TENANT, key, token)
    assert again["id"] == first["id"]
    assert again["task_id"] == record.task_id
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None and stored.state == TaskState.WORKING


async def test_a_message_is_not_retaken_before_the_idle_time(
    hub: Hub, mail, service
) -> None:
    key, token = await enrol(service)
    await mailed(hub)
    assert len(await mail.take(DEFAULT_TENANT, key, token)) == 1
    assert mail_module.RETAKE_IDLE > 0
    assert await mail.take(DEFAULT_TENANT, key, token) == []


async def test_an_acked_message_does_not_come_back(
    hub: Hub, mail, inbox, service, monkeypatch
) -> None:
    monkeypatch.setattr(mail_module, "RETAKE_IDLE", 0)
    key, token = await enrol(service)
    await mailed(hub)
    [one] = await mail.take(DEFAULT_TENANT, key, token)
    assert await mail.ack(DEFAULT_TENANT, key, token, [one["id"]]) == 1
    assert await mail.take(DEFAULT_TENANT, key, token) == []
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 0


async def test_a_take_delivers_a_message_whose_task_is_terminal(
    hub: Hub, mail, inbox, records, service
) -> None:
    # Changed: a take used to ack and skip a message whose task had ended.
    key, token = await enrol(service)
    done = await mailed(hub, "one")
    await records.update(
        DEFAULT_TENANT,
        done.task_id,
        lambda old: old.model_copy(update={"state": TaskState.CANCELLED}),
    )
    [one] = await mail.take(DEFAULT_TENANT, key, token)
    assert one["task_id"] == done.task_id
    assert one["text"] == "one"
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1  # delivered, not acked
    stored = await records.get(DEFAULT_TENANT, done.task_id)
    assert stored is not None and stored.state == TaskState.CANCELLED


async def test_a_take_delivers_the_terminal_and_the_rest(
    hub: Hub, mail, inbox, records, service
) -> None:
    key, token = await enrol(service)
    dead = await mailed(hub, "dead")
    await records.update(
        DEFAULT_TENANT,
        dead.task_id,
        lambda old: old.model_copy(update={"state": TaskState.FAILED}),
    )
    other = await hub.send(
        DEFAULT_TENANT, "bob", SendRequest(to="ops/x", message="alive"), wait=0
    )
    taken = await mail.take(DEFAULT_TENANT, key, token)
    assert sorted(t["task_id"] for t in taken) == sorted([dead.task_id, other.task_id])
    assert (await records.get(DEFAULT_TENANT, other.task_id)).state == TaskState.WORKING
    assert (await records.get(DEFAULT_TENANT, dead.task_id)).state == TaskState.FAILED
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 2


async def test_a_take_delivers_a_message_whose_task_is_gone(
    hub: Hub, mail, inbox, records, service
) -> None:
    key, token = await enrol(service)
    record = await mailed(hub)
    await records._store.delete(f"t:default:task:{record.task_id}")
    [one] = await mail.take(DEFAULT_TENANT, key, token)
    assert one["task_id"] == record.task_id
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1


async def test_a_take_waits_no_longer_than_max_wait(
    app_short, service_short, mail_short
) -> None:
    key, token = await enrol(service_short)
    async with asyncio.timeout(ENDS):
        taken = await mail_short.take(DEFAULT_TENANT, key, token, wait=3600)
    assert taken == []


@pytest.fixture
def app_short(state):
    return state(members={"message_ttl": TTL}, default_wait=0.05, max_wait=0.2)


@pytest.fixture
async def service_short(app_short) -> Members:
    return await app_short.resolve(Members)


@pytest.fixture
async def mail_short(app_short) -> Mail:
    return await app_short.resolve(Mail)


async def test_a_take_honours_count(hub: Hub, mail, service) -> None:
    key, token = await enrol(service)
    for n in range(3):
        await hub.send(
            DEFAULT_TENANT,
            "c" + str(n),
            SendRequest(to="ops/x", message=str(n)),
            wait=0,
        )
    assert len(await mail.take(DEFAULT_TENANT, key, token, count=2)) == 2
    assert len(await mail.take(DEFAULT_TENANT, key, token, count=2)) == 1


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
        await mail.take(DEFAULT_TENANT, key, token, **arguments)


async def test_a_retake_does_not_cancel_the_timer_either(
    hub: Hub, docket, mail, service, monkeypatch
) -> None:
    # Changed: a retake used to retry the cancel a first take failed to make.
    wire(docket, hub, mail)
    monkeypatch.setattr(mail_module, "RETAKE_IDLE", 0)
    key, token = await enrol(service)
    record = await mailed(hub)
    [first] = await mail.take(DEFAULT_TENANT, key, token)
    [again] = await mail.take(DEFAULT_TENANT, key, token)
    assert again["id"] == first["id"]
    assert docket.cancelled == []
    assert expire_key(DEFAULT_TENANT, record.task_id) in docket.timers


async def test_a_failure_mid_batch_loses_nothing(
    hub: Hub, mail, inbox, records, service, monkeypatch
) -> None:
    monkeypatch.setattr(mail_module, "RETAKE_IDLE", 0)
    key, token = await enrol(service)
    sent = [
        await hub.send(
            DEFAULT_TENANT, f"c{n}", SendRequest(to="ops/x", message=str(n)), wait=0
        )
        for n in range(3)
    ]
    real = records.update
    calls = 0

    async def failing(tenant: str, task_id: str, change: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("store down")
        return await real(tenant, task_id, change)

    monkeypatch.setattr(records, "update", failing)
    with pytest.raises(RuntimeError):
        await mail.take(DEFAULT_TENANT, key, token)
    monkeypatch.setattr(records, "update", real)
    again = await mail.take(DEFAULT_TENANT, key, token)
    assert sorted(m["task_id"] for m in again) == sorted(r.task_id for r in sent)
    for r in sent:
        stored = await records.get(DEFAULT_TENANT, r.task_id)
        assert stored is not None and stored.state == TaskState.WORKING
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 3


async def test_a_take_delivers_messages_whose_tasks_are_gone_at_once(
    app_short, service_short, mail_short
) -> None:
    # Changed: such messages used to be skipped, and the take looked again.
    key, token = await enrol(service_short)
    inbox = await app_short.resolve(Inbox)
    for n in range(3):
        await inbox.send(
            box_name(DEFAULT_TENANT, key),
            {"task_id": f"tsk_gone{n}", "context_id": "c", "from": "a", "text": "x"},
        )
    loop = asyncio.get_running_loop()
    started = loop.time()
    taken = await mail_short.take(DEFAULT_TENANT, key, token, wait=3600)
    assert [t["task_id"] for t in taken] == ["tsk_gone0", "tsk_gone1", "tsk_gone2"]
    assert loop.time() - started < 5
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 3


# --- Authorisation ---


async def test_a_take_with_a_wrong_token_is_forbidden(
    hub: Hub, mail, inbox, service
) -> None:
    key, _ = await enrol(service)
    await mailed(hub)
    for token in ("wrong", None):
        with pytest.raises(MemberForbidden):
            await mail.take(DEFAULT_TENANT, key, token)
        with pytest.raises(MemberForbidden):
            await mail.ack(DEFAULT_TENANT, key, token, [])
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1


async def test_an_unknown_key_is_not_found_and_makes_no_box(mail, inbox, store) -> None:
    for key in (STRANGER, "nonsense"):
        with pytest.raises(MemberNotFound):
            await mail.take(DEFAULT_TENANT, key, "t")
        with pytest.raises(MemberNotFound):
            await mail.ack(DEFAULT_TENANT, key, "t", [])
    assert await inbox.size(box_name(DEFAULT_TENANT, STRANGER)) == 0
    assert [k async for k in store.keys("inbox:")] == []


async def test_an_open_key_nobody_joined_yet_cannot_be_taken(hub: Hub, mail) -> None:
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="open/ghost", message="hi"), wait=0
    )
    assert record.box is not None
    with pytest.raises(MemberNotFound):
        await mail.take(DEFAULT_TENANT, record.box, "t")


# --- Acknowledging ---


async def test_ack_counts_what_it_removed(hub: Hub, mail, inbox, service) -> None:
    key, token = await enrol(service)
    await mailed(hub)
    [one] = await mail.take(DEFAULT_TENANT, key, token)
    assert await mail.ack(DEFAULT_TENANT, key, token, [one["id"]]) == 1
    assert await mail.ack(DEFAULT_TENANT, key, token, [one["id"]]) == 0
    assert await mail.ack(DEFAULT_TENANT, key, token, []) == 0


async def test_ack_of_a_malformed_id_is_invalid(mail, service) -> None:
    key, token = await enrol(service)
    with pytest.raises(InvalidRequest) as seen:
        await mail.ack(DEFAULT_TENANT, key, token, ["not an id"])
    assert "not an id" not in str(seen.value)


async def test_ack_touches_only_the_members_own_box(
    hub: Hub, mail, inbox, service
) -> None:
    key, token = await enrol(service)
    other, other_token = await enrol(service, "y")
    await mailed(hub, to="ops/y")
    [one] = await mail.take(DEFAULT_TENANT, other, other_token)
    assert await mail.ack(DEFAULT_TENANT, key, token, [one["id"]]) == 0
    assert await inbox.size(box_name(DEFAULT_TENANT, other)) == 1


# --- The inbox's reads: peek, one message, the _next cursor (#65, MCP-32) ---


async def sent(hub: Hub, sender: str, text: str, to: str = "ops/x"):
    """A message from ``sender``: one sender per message, so none supersedes another."""
    return await hub.send(
        DEFAULT_TENANT, sender, SendRequest(to=to, message=text), wait=0
    )


async def test_peek_lists_without_taking_or_starting(
    hub: Hub, mail, records, service
) -> None:
    key, token = await enrol(service)
    first = await sent(hub, "alice", "a")
    second = await sent(hub, "bob", "b")
    peeked = await mail.peek(DEFAULT_TENANT, key)
    assert [m["text"] for m in peeked] == ["a", "b"]
    assert [m["task_id"] for m in peeked] == [first.task_id, second.task_id]
    assert [m["from"] for m in peeked] == ["alice", "bob"]
    assert peeked[0]["context_id"] == first.context_id
    assert all(isinstance(m["id"], str) for m in peeked)
    for record in (first, second):
        stored = await records.get(DEFAULT_TENANT, record.task_id)
        assert stored is not None and stored.state == TaskState.SUBMITTED
    taken = await mail.take(DEFAULT_TENANT, key, token)
    assert [m["text"] for m in taken] == ["a", "b"]  # nothing was taken


async def test_peek_honours_count(hub: Hub, mail, service) -> None:
    key, _ = await enrol(service)
    for n in range(3):
        await sent(hub, f"c{n}", str(n))
    assert [m["text"] for m in await mail.peek(DEFAULT_TENANT, key, count=2)] == [
        "0",
        "1",
    ]


async def test_message_finds_one_by_id_and_misses_others(
    hub: Hub, mail, inbox, service, monkeypatch
) -> None:
    key, _ = await enrol(service)
    other, _ = await enrol(service, "y")
    record = await sent(hub, "alice", "hi")
    [peeked] = await mail.peek(DEFAULT_TENANT, key)
    assert await mail.message(DEFAULT_TENANT, key, peeked["id"]) == peeked
    assert peeked["task_id"] == record.task_id and peeked["text"] == "hi"
    assert await mail.message(DEFAULT_TENANT, key, "9-9") is None
    assert await mail.message(DEFAULT_TENANT, other, peeked["id"]) is None

    async def asked(*_: Any, **__: Any) -> Any:
        raise AssertionError("a bad id reached the store")

    monkeypatch.setattr(inbox, "peek", asked)
    for bad in ("abc", "1-0-0", "1-x", "1" + "0" * 25 + "-0", "", "-1", "\u0661-0"):
        assert await mail.message(DEFAULT_TENANT, key, bad) is None


async def test_next_gives_the_oldest_and_starts_its_task(
    hub: Hub, mail, records, service
) -> None:
    key, _ = await enrol(service)
    first = await sent(hub, "alice", "a")
    second = await sent(hub, "bob", "b")
    given, remaining = await mail.next(DEFAULT_TENANT, key)
    assert given is not None
    assert given["text"] == "a" and given["task_id"] == first.task_id
    assert given["from"] == "alice" and given["context_id"] == first.context_id
    assert remaining == 1
    started = await records.get(DEFAULT_TENANT, first.task_id)
    assert started is not None and started.state == TaskState.WORKING
    waiting_ = await records.get(DEFAULT_TENANT, second.task_id)
    assert waiting_ is not None and waiting_.state == TaskState.SUBMITTED


async def test_next_acks_what_it_gave_before(hub: Hub, mail, inbox, service) -> None:
    key, _ = await enrol(service)
    await sent(hub, "alice", "a")
    await sent(hub, "bob", "b")
    box = box_name(DEFAULT_TENANT, key)
    a, remaining = await mail.next(DEFAULT_TENANT, key)
    assert a is not None and a["text"] == "a" and remaining == 1
    b, remaining = await mail.next(DEFAULT_TENANT, key)
    assert b is not None and b["text"] == "b" and remaining == 0
    assert await inbox.size(box) == 1  # a is acked, b is held
    assert await mail.next(DEFAULT_TENANT, key) == (None, 0)
    assert await inbox.size(box) == 0


async def test_an_unread_next_comes_back_only_once_idle(
    hub: Hub, mail, service, monkeypatch
) -> None:
    key, token = await enrol(service)
    await sent(hub, "alice", "a")
    [taken] = await mail.take(DEFAULT_TENANT, key, token)  # a hook's, never acked
    assert await mail.next(DEFAULT_TENANT, key) == (None, 1)  # not idle yet
    monkeypatch.setattr(mail_module, "RETAKE_IDLE", 0)
    again, remaining = await mail.next(DEFAULT_TENANT, key)
    assert again is not None and again["id"] == taken["id"] and remaining == 0


async def test_next_never_acks_a_hooks_take(hub: Hub, mail, inbox, service) -> None:
    key, token = await enrol(service)
    await sent(hub, "alice", "a")
    [taken] = await mail.take(DEFAULT_TENANT, key, token)
    assert await mail.next(DEFAULT_TENANT, key) == (None, 1)
    assert await mail.next(DEFAULT_TENANT, key) == (None, 1)
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1
    assert await mail.ack(DEFAULT_TENANT, key, token, [taken["id"]]) == 1


async def test_next_on_an_empty_box_makes_nothing(mail, service, store) -> None:
    key, _ = await enrol(service)
    assert await mail.next(DEFAULT_TENANT, key) == (None, 0)
    assert await mail.next(DEFAULT_TENANT, key) == (None, 0)
    assert [k async for k in store.keys("inbox:")] == []


async def test_next_counts_what_remains_held_elsewhere(hub: Hub, mail, service) -> None:
    key, token = await enrol(service)
    await sent(hub, "alice", "a")
    await sent(hub, "bob", "b")
    [held] = await mail.take(DEFAULT_TENANT, key, token, count=1)
    assert held["text"] == "a"
    given, remaining = await mail.next(DEFAULT_TENANT, key)
    assert given is not None and given["text"] == "b"
    assert remaining == 1  # the hook's take of a, not acked yet


async def test_an_ack_by_next_clears_the_wake(
    app, hub: Hub, docket, mail, members, service
) -> None:
    """The real wake: it holds while ``_next``'s message is unacknowledged, and the
    read that acknowledges it and finds the box empty clears it."""
    from kubed.hotline.domain import hash_token
    from kubed.hotline.hub.wakes import lapse_key

    docket.provided["wakes"] = await app.resolve(Wakes)
    key, token = await enrol(service)
    await sent(hub, "alice", "a")
    await members.drop_presence(DEFAULT_TENANT, key, hash_token(token))
    await docket.fire(lapse_key(DEFAULT_TENANT, key))
    assert await members.wake(DEFAULT_TENANT, key) is not None
    given, _ = await mail.next(DEFAULT_TENANT, key)
    assert given is not None
    assert await members.wake(DEFAULT_TENANT, key) is not None  # nothing acked yet
    assert await mail.next(DEFAULT_TENANT, key) == (None, 0)
    assert await members.wake(DEFAULT_TENANT, key) is None


# --- The count a send's inbox link shows: what _next has not given yet (#66) ---


async def test_unread_counts_the_whole_box(hub: Hub, mail, service) -> None:
    await enrol(service)
    for n in range(3):
        await sent(hub, f"c{n}", str(n))
    assert await hub.unread(DEFAULT_TENANT, "ops/x") == 3
    assert await mail.unread(DEFAULT_TENANT, "ops", "x") == 3


async def test_unread_leaves_out_what_next_gave(hub: Hub, mail, service) -> None:
    key, _ = await enrol(service)
    for n in range(3):
        await sent(hub, f"c{n}", str(n))
    a, _ = await mail.next(DEFAULT_TENANT, key)
    assert a is not None and a["text"] == "0"
    assert await hub.unread(DEFAULT_TENANT, "ops/x") == 2
    b, _ = await mail.next(DEFAULT_TENANT, key)  # a is acked, b is held
    assert b is not None and b["text"] == "1"
    assert await hub.unread(DEFAULT_TENANT, "ops/x") == 1


async def test_unread_counts_a_hooks_take(hub: Hub, mail, service) -> None:
    key, token = await enrol(service)
    await sent(hub, "alice", "a")
    await sent(hub, "bob", "b")
    [taken] = await mail.take(DEFAULT_TENANT, key, token, count=1)  # never acked
    assert taken["text"] == "a"
    assert await hub.unread(DEFAULT_TENANT, "ops/x") == 2


async def test_unread_is_0_for_no_member_and_another_tenant(
    hub: Hub, mail, service, store
) -> None:
    await enrol(service)
    await sent(hub, "alice", "a")
    before = {k async for k in store.keys("")}
    assert await hub.unread(DEFAULT_TENANT, "ops/nobody") == 0
    assert await hub.unread("other", "ops/x") == 0
    assert await mail.unread("other", "ops", "x") == 0
    assert {k async for k in store.keys("")} == before  # it reads only


# --- A follow-up to a mail task ---


async def test_a_follow_up_to_a_mail_task_is_refused_then_terminal(
    hub: Hub, docket, mail, service
) -> None:
    wire(docket, hub, mail)
    await enrol(service)
    record = await mailed(hub)
    follow = SendRequest(to="ops/x", message="more", task_id=record.task_id)
    with pytest.raises(TaskNotAcceptingInput) as seen:
        await hub.send(DEFAULT_TENANT, "alice", follow, wait=0)
    assert not isinstance(seen.value, TaskTerminal)
    await docket.fire(expire_key(DEFAULT_TENANT, record.task_id))
    with pytest.raises(TaskTerminal):
        await hub.send(DEFAULT_TENANT, "alice", follow, wait=0)


# --- Races ---


@pytest.mark.parametrize("round_", range(6))
async def test_a_take_and_an_expiry_end_in_one_state(
    hub: Hub, docket, mail, inbox, records, service, racy, round_
) -> None:
    wire(docket, hub, mail)
    key, token = await enrol(service)
    record = await mailed(hub)
    results = await asyncio.gather(
        mail.take(DEFAULT_TENANT, key, token),
        docket.fire(expire_key(DEFAULT_TENANT, record.task_id)),
        return_exceptions=True,
    )
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    # Either order leaves a failed task: the take's move to working loses a race
    # to the expiry, or the expiry then fails the working task.
    assert stored.state == TaskState.FAILED
    assert stored.status_message == no_answer("ops/x")
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1
    assert not any(isinstance(r, BaseException) for r in results)


# --- The final review's rulings ---


async def test_a_member_that_has_left_cannot_take_or_ack(
    hub: Hub, mail, inbox, records, service
) -> None:
    key, token = await enrol(service)
    record = await mailed(hub)
    await service.leave(DEFAULT_TENANT, key, token)
    with pytest.raises(MemberForbidden) as seen:
        await mail.take(DEFAULT_TENANT, key, token)
    assert str(seen.value) == "the member has left"
    with pytest.raises(MemberForbidden):
        await mail.ack(DEFAULT_TENANT, key, token, [])
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None and stored.state == TaskState.SUBMITTED


async def test_a_take_with_a_huge_count_is_invalid(mail, service) -> None:
    key, token = await enrol(service)
    with pytest.raises(InvalidRequest):
        await mail.take(DEFAULT_TENANT, key, token, count=10**30)
    with pytest.raises(InvalidRequest):
        await mail.take(DEFAULT_TENANT, key, token, count=1001)


async def test_a_take_with_a_huge_wait_is_invalid(mail, service) -> None:
    key, token = await enrol(service)
    with pytest.raises(InvalidRequest):
        await mail.take(DEFAULT_TENANT, key, token, wait=10**400)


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
        await hub.accept(DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"))


async def test_mail_timers_cancel_says_nothing_without_a_docket(app) -> None:
    from kubed.mcp.tasks import Docket

    from kubed.hotline.hub import MailTimers

    # Outside a serving app, Docket doesn't resolve: there are no timers here.
    await MailTimers(lambda: app.resolve(Docket)).cancel(DEFAULT_TENANT, "tsk_x")

    async def broken() -> Any:
        raise ConnectionError("down")

    with pytest.raises(ConnectionError):
        await MailTimers(broken).cancel(DEFAULT_TENANT, "tsk_x")


# --- Answers: a send to the sender of an open task ends that task (#15, Decided 3) ---


def said(record) -> list[str]:
    return [m.parts[0].text for m in record.messages if m.role == "agent"]


async def test_an_answer_completes_the_open_task_and_posts_nothing(
    hub: Hub, docket, inbox, records, service
) -> None:
    key, _ = await enrol(service)
    other, _ = await enrol(service, "y")
    asked = await mailed(hub, "q")
    answer = await hub.send(
        DEFAULT_TENANT, "ops/x", SendRequest(to="alice", message="done"), wait=0
    )
    assert answer.task_id == asked.task_id
    assert answer.state == TaskState.COMPLETED
    assert said(answer) == ["done"]
    assert answer.pending_inputs == []
    assert expire_key(DEFAULT_TENANT, asked.task_id) in docket.cancelled
    stored = await records.get(DEFAULT_TENANT, asked.task_id)
    assert stored is not None and stored.state == TaskState.COMPLETED
    assert await records.pair(DEFAULT_TENANT, "alice", "ops/x") is None
    # Nothing was posted for it, and no task was made for the answer.
    assert [m["task_id"] for m in await waiting(inbox, key)] == [asked.task_id]
    assert await inbox.size(box_name(DEFAULT_TENANT, other)) == 0
    assert [k for k, _ in docket.added] == [expire_key(DEFAULT_TENANT, asked.task_id)]


async def test_an_answer_needs_no_matching_context(hub: Hub, service) -> None:
    await enrol(service)
    asked = await mailed(hub, "q")
    answer = await hub.send(
        DEFAULT_TENANT,
        "ops/x",
        SendRequest(to="alice", message="a", context_id="ctx_unrelated"),
        wait=0,
    )
    assert answer.task_id == asked.task_id
    assert answer.state == TaskState.COMPLETED


async def test_an_answer_from_the_wrong_member_does_nothing(
    hub: Hub, docket, records, service
) -> None:
    await enrol(service)
    await enrol(service, "y")
    asked = await mailed(hub, "q")
    with pytest.raises(UnknownAgent):
        await hub.send(
            DEFAULT_TENANT, "ops/y", SendRequest(to="alice", message="mine"), wait=0
        )
    stored = await records.get(DEFAULT_TENANT, asked.task_id)
    assert stored is not None and stored.state == TaskState.SUBMITTED
    assert said(stored) == []
    assert docket.cancelled == []


async def test_an_answer_to_a_backend_task_does_nothing(
    hub: Hub, docket, records, scripted: Scripted, service
) -> None:
    from tests.fakes import completed

    wire(docket, hub)
    scripted.results = [completed("hi")]
    backend = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="assistant", message="x"), wait=5
    )
    # Even a pair that names it is no mail: it is left as it is.
    await records.claim_pair(DEFAULT_TENANT, "alice", "ops/x", backend.task_id)
    with pytest.raises(UnknownAgent):
        await hub.send(
            DEFAULT_TENANT, "ops/x", SendRequest(to="alice", message="mine"), wait=0
        )
    stored = await records.get(DEFAULT_TENANT, backend.task_id)
    assert stored is not None and stored.version == backend.version


async def test_a_send_with_nothing_open_to_a_non_agent_is_unknown(
    hub: Hub, service
) -> None:
    await enrol(service)
    with pytest.raises(UnknownAgent):
        await hub.send(
            DEFAULT_TENANT, "ops/x", SendRequest(to="alice", message="hello"), wait=0
        )


async def test_a_by_the_way_send_with_nothing_open_is_a_new_message(
    hub: Hub, inbox, service
) -> None:
    x, _ = await enrol(service)
    await enrol(service, "y")
    first = await hub.send(
        DEFAULT_TENANT, "ops/x", SendRequest(to="ops/y", message="q"), wait=0
    )
    answer = await hub.send(
        DEFAULT_TENANT, "ops/y", SendRequest(to="ops/x", message="a"), wait=0
    )
    assert answer.task_id == first.task_id and answer.state == TaskState.COMPLETED
    btw = await hub.send(
        DEFAULT_TENANT, "ops/y", SendRequest(to="ops/x", message="btw"), wait=0
    )
    assert btw.task_id != first.task_id
    assert btw.state == TaskState.SUBMITTED
    assert btw.box == x
    assert [m["text"] for m in await waiting(inbox, x)] == ["btw"]


async def test_a_self_asserted_caller_answers_like_a_member(hub: Hub, service) -> None:
    # No member headers: the caller is whatever it says it is (Dr K accepts it).
    await enrol(service)
    asked = await mailed(hub, "q")
    answer = await hub.send(
        DEFAULT_TENANT, "ops/x", SendRequest(to="alice", message="ok"), wait=0
    )
    assert (answer.task_id, answer.state) == (asked.task_id, TaskState.COMPLETED)


async def test_a_bare_name_answers_as_default_namespace(hub: Hub, service) -> None:
    await enrol(service, "z", "default")
    asked = await mailed(hub, "q", "z")
    answer = await hub.send(
        DEFAULT_TENANT, "default/z", SendRequest(to="alice", message="ok"), wait=0
    )
    assert answer.task_id == asked.task_id


# --- Supersede (#15, Decided 4) ---


async def test_a_new_send_supersedes_the_open_one_and_keeps_its_message(
    hub: Hub, docket, inbox, records, service
) -> None:
    key, _ = await enrol(service)
    old = await mailed(hub, "first")
    new = await mailed(hub, "second")
    assert new.task_id != old.task_id and new.state == TaskState.SUBMITTED
    ended = await records.get(DEFAULT_TENANT, old.task_id)
    assert ended is not None
    assert ended.state == TaskState.CANCELLED
    assert ended.status_message == "superseded by a newer message"
    assert expire_key(DEFAULT_TENANT, old.task_id) in docket.cancelled
    assert await records.pair(DEFAULT_TENANT, "alice", "ops/x") == new.task_id
    assert [m["text"] for m in await waiting(inbox, key)] == ["first", "second"]


async def test_a_supersede_settles_the_context_for_the_new_send(
    hub: Hub, records, service
) -> None:
    await enrol(service)
    old = await mailed(hub, "first")
    new = await hub.send(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="ops/x", message="second", context_id=old.context_id),
        wait=0,
    )
    assert new.context_id == old.context_id
    ended = await records.get(DEFAULT_TENANT, old.task_id)
    assert ended is not None and ended.state == TaskState.CANCELLED


async def test_a_send_that_answers_never_also_supersedes(
    hub: Hub, records, service
) -> None:
    await enrol(service)
    await enrol(service, "y")
    mine = await hub.send(
        DEFAULT_TENANT, "ops/x", SendRequest(to="ops/y", message="q"), wait=0
    )
    theirs = await hub.send(
        DEFAULT_TENANT, "ops/y", SendRequest(to="ops/x", message="q2"), wait=0
    )
    assert theirs.task_id == mine.task_id
    assert theirs.state == TaskState.COMPLETED
    assert await records.pair(DEFAULT_TENANT, "ops/y", "ops/x") is None


async def test_a_redelivered_send_does_not_supersede_itself(
    hub: Hub, records, service
) -> None:
    await enrol(service)
    request = SendRequest(to="ops/x", message="once")
    first = await hub.accept(DEFAULT_TENANT, "alice", request, task_id="tsk_aa")
    again = await hub.accept(DEFAULT_TENANT, "alice", request, task_id="tsk_aa")
    assert again.record.task_id == first.record.task_id
    stored = await records.get(DEFAULT_TENANT, "tsk_aa")
    assert stored is not None and stored.state == TaskState.SUBMITTED


async def test_a_cancel_clears_the_pair(hub: Hub, records, service) -> None:
    await enrol(service)
    asked = await mailed(hub)
    assert await records.pair(DEFAULT_TENANT, "alice", "ops/x") == asked.task_id
    await hub.cancel(DEFAULT_TENANT, "alice", asked.task_id)
    assert await records.pair(DEFAULT_TENANT, "alice", "ops/x") is None


async def test_an_expiry_clears_the_pair(
    hub: Hub, docket, mail, records, service
) -> None:
    wire(docket, hub, mail)
    await enrol(service)
    asked = await mailed(hub)
    await docket.fire(expire_key(DEFAULT_TENANT, asked.task_id))
    assert await records.pair(DEFAULT_TENANT, "alice", "ops/x") is None


# --- Answers shown to the sender ---


async def test_an_answer_shows_in_the_senders_mcp_and_a2a_views(
    app, hub: Hub, service
) -> None:
    await enrol(service)
    sent = await app.server.call_tool(
        "send_message", {"to": "ops/x", "message": "q", "wait_seconds": 0.05}
    )
    task_id = sent.structured_content["task_id"]
    await hub.send(
        DEFAULT_TENANT,
        "ops/x",
        SendRequest(to="anonymous", message="the answer"),
        wait=0,
    )
    async with Client(app.server) as client:
        read = await client.read_resource(f"a2a://tasks/{task_id}")
    result = json.loads(read[0].text)
    assert result["state"] == "completed"
    assert result["message"] == "the answer"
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
        await hub.send(
            DEFAULT_TENANT, "ops/x", SendRequest(to="a2a", message="a2a answer"), wait=0
        )
        got = await rpc(http, "GetTask", {"id": a2a_id}, path="/agents/ops/x/a2a")
    task = got.json()["result"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert "a2a answer" in str(task)


async def test_an_answer_wakes_a_waiting_sender(hub: Hub, records, service) -> None:
    await enrol(service)
    waiter = asyncio.ensure_future(
        hub.send(
            DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"), wait=ENDS
        )
    )
    async with asyncio.timeout(ENDS):
        while not await records.pair(DEFAULT_TENANT, "alice", "ops/x"):
            await asyncio.sleep(0.001)
    await hub.send(
        DEFAULT_TENANT, "ops/x", SendRequest(to="alice", message="ok"), wait=0
    )
    async with asyncio.timeout(ENDS):
        record = await waiter
    assert record.state == TaskState.COMPLETED


async def test_an_a2a_sender_waits_for_the_members_answer(engine) -> None:
    app = create_app(config(engine) | {"members": {"message_ttl": TTL}})
    service = await app.resolve(Members)
    mail = await app.resolve(Mail)
    hub = await app.resolve(Hub)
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
        async with asyncio.timeout(ENDS):
            while not (taken := await mail.take(DEFAULT_TENANT, key, token)):
                await asyncio.sleep(0.001)
        [one] = taken
        assert one["text"] == "ping"
        await mail.ack(DEFAULT_TENANT, key, token, [one["id"]])
        await hub.send(
            DEFAULT_TENANT, "ops/x", SendRequest(to="a2a", message="pong"), wait=0
        )
        async with asyncio.timeout(ENDS):
            answer = await sent
    task = answer.json()["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert "pong" in str(task)


# --- Races ---


@pytest.mark.parametrize("round_", range(6))
async def test_two_answers_race_to_one_completion(
    hub: Hub, records, service, racy, round_
) -> None:
    await enrol(service)
    asked = await mailed(hub)
    results = await asyncio.gather(
        hub.send(DEFAULT_TENANT, "ops/x", SendRequest(to="alice", message="a"), wait=0),
        hub.send(DEFAULT_TENANT, "ops/x", SendRequest(to="alice", message="b"), wait=0),
        return_exceptions=True,
    )
    stored = await records.get(DEFAULT_TENANT, asked.task_id)
    assert stored is not None and stored.state == TaskState.COMPLETED
    assert len(said(stored)) == 1
    # The loser found nothing open: alice is no agent, so it is unknown.
    assert sorted(type(r).__name__ for r in results) == ["TaskRecord", "UnknownAgent"]


@pytest.mark.parametrize("round_", range(6))
async def test_a_take_an_answer_and_an_expiry_end_in_one_state(
    hub: Hub, docket, mail, records, service, racy, round_
) -> None:
    wire(docket, hub, mail)
    key, token = await enrol(service)
    asked = await mailed(hub)
    results = await asyncio.gather(
        mail.take(DEFAULT_TENANT, key, token),
        hub.send(DEFAULT_TENANT, "ops/x", SendRequest(to="alice", message="r"), wait=0),
        docket.fire(expire_key(DEFAULT_TENANT, asked.task_id)),
        return_exceptions=True,
    )
    stored = await records.get(DEFAULT_TENANT, asked.task_id)
    assert stored is not None
    assert stored.state in (TaskState.COMPLETED, TaskState.FAILED)
    if stored.state == TaskState.COMPLETED:
        assert said(stored) == ["r"]
        assert stored.status_message is None
    else:
        assert said(stored) == []
        assert isinstance(results[1], UnknownAgent)
    assert not isinstance(results[0], BaseException)
    assert results[2] is None
    assert await records.pair(DEFAULT_TENANT, "alice", "ops/x") is None


@pytest.mark.parametrize("round_", range(6))
async def test_an_answer_and_a_supersede_end_in_one_state(
    hub: Hub, records, service, racy, round_
) -> None:
    await enrol(service)
    old = await mailed(hub, "first")
    results = await asyncio.gather(
        hub.send(
            DEFAULT_TENANT, "ops/x", SendRequest(to="alice", message="ans"), wait=0
        ),
        mailed(hub, "second"),
        return_exceptions=True,
    )
    stored = await records.get(DEFAULT_TENANT, old.task_id)
    assert stored is not None
    assert stored.state in (TaskState.COMPLETED, TaskState.CANCELLED)
    if stored.state == TaskState.COMPLETED:
        assert said(stored) == ["ans"]
    else:
        assert said(stored) == []
        assert stored.status_message == "superseded by a newer message"
    assert not any(isinstance(r, BaseException) for r in results[1:])


# --- Review fixes: a refusal keeps the open task; redelivery; racing sends ---


@pytest.mark.parametrize("round_", range(6))
async def test_two_racing_sends_leave_one_open_task(
    hub: Hub, inbox, records, service, racy, round_
) -> None:
    key, _ = await enrol(service)
    first, second = await asyncio.gather(mailed(hub, "one"), mailed(hub, "two"))
    stored = [await records.get(DEFAULT_TENANT, t.task_id) for t in (first, second)]
    states = sorted(t.state for t in stored if t is not None)
    assert states == [TaskState.CANCELLED, TaskState.SUBMITTED]
    [open_] = [t for t in stored if t.state == TaskState.SUBMITTED]
    [gone] = [t for t in stored if t.state == TaskState.CANCELLED]
    assert gone.status_message == "superseded by a newer message"
    assert await records.pair(DEFAULT_TENANT, "alice", "ops/x") == open_.task_id
    assert sorted(m["text"] for m in await waiting(inbox, key)) == ["one", "two"]


async def test_a_send_refused_for_its_context_keeps_the_open_task(
    hub: Hub, docket, records, service
) -> None:
    from kubed.hotline.domain import ContextNotFound

    await enrol(service)
    old = await mailed(hub, "first")
    with pytest.raises(ContextNotFound):
        await hub.send(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="ops/x", message="two", context_id="ctx_nobody"),
            wait=0,
        )
    stored = await records.get(DEFAULT_TENANT, old.task_id)
    assert stored is not None and stored.state == TaskState.SUBMITTED
    assert await records.pair(DEFAULT_TENANT, "alice", "ops/x") == old.task_id
    assert expire_key(DEFAULT_TENANT, old.task_id) not in docket.cancelled


async def test_a_redelivered_older_send_supersedes_nothing(
    hub: Hub, records, service
) -> None:
    await enrol(service)
    request = SendRequest(to="ops/x", message="one")
    older = await hub.accept(DEFAULT_TENANT, "alice", request, task_id="tsk_old")
    newer = await mailed(hub, "two")
    again = await hub.accept(DEFAULT_TENANT, "alice", request, task_id="tsk_old")
    assert again.record.task_id == older.record.task_id
    stored = await records.get(DEFAULT_TENANT, newer.task_id)
    assert stored is not None and stored.state == TaskState.SUBMITTED
    assert await records.pair(DEFAULT_TENANT, "alice", "ops/x") == newer.task_id


async def test_a_failure_ending_the_displaced_task_does_not_fail_the_new_one(
    hub: Hub, inbox, records, service, monkeypatch
) -> None:
    key, _ = await enrol(service)
    old = await mailed(hub, "first")
    real = Hub._end_superseded
    calls = 0

    async def boom(self, caller, agent, task_id):
        nonlocal calls
        calls += 1
        if calls == 1:  # the early one sees no pair: this is the one after the create
            raise RuntimeError("store hiccup")
        await real(self, caller, agent, task_id)

    monkeypatch.setattr(Hub, "_end_superseded", boom)
    # Make the early supersede see nothing, so the displaced one is found late.
    real_pair = records.pair

    async def blind(tenant, caller, agent):
        return None

    monkeypatch.setattr(records, "pair", blind)
    new = await mailed(hub, "second")
    monkeypatch.setattr(records, "pair", real_pair)
    stored = await records.get(DEFAULT_TENANT, new.task_id)
    assert stored is not None and stored.state == TaskState.SUBMITTED
    assert stored.status_message is None
    still = await records.get(DEFAULT_TENANT, old.task_id)
    assert still is not None and still.state == TaskState.SUBMITTED
    assert [m["text"] for m in await waiting(inbox, key)] == ["first", "second"]


async def test_a_redelivered_answer_returns_the_same_completed_task(
    hub: Hub, inbox, records, service
) -> None:
    await enrol(service)
    asked = await mailed(hub, "q")
    request = SendRequest(to="alice", message="done")
    first = await hub.accept(DEFAULT_TENANT, "ops/x", request, task_id="tsk_ans")
    again = await hub.accept(DEFAULT_TENANT, "ops/x", request, task_id="tsk_ans")
    assert first.record.task_id == again.record.task_id == asked.task_id
    assert again.record.state == TaskState.COMPLETED
    assert await records.get(DEFAULT_TENANT, "tsk_ans") is None
    stored = await records.get(DEFAULT_TENANT, asked.task_id)
    assert stored is not None and said(stored) == ["done"]


# --- Final review, pass A: arm before supersede; no Docket; ttls; failed writes ---


async def test_a_failed_arm_keeps_the_open_task(
    hub: Hub, docket, inbox, records, service, monkeypatch
) -> None:
    """R4: a refused send never destroys the open task. The expiry is armed first, so
    a Docket that fails there leaves the open task and its pair as they were."""
    key, _ = await enrol(service)
    old = await mailed(hub, "first")

    def broken(*args: Any, **kwargs: Any):
        raise ConnectionError("down")

    monkeypatch.setattr(docket, "add", broken)
    with pytest.raises(ConnectionError):
        await mailed(hub, "second")
    stored = await records.get(DEFAULT_TENANT, old.task_id)
    assert stored is not None and stored.state == TaskState.SUBMITTED
    assert stored.status_message is None
    assert await records.pair(DEFAULT_TENANT, "alice", "ops/x") == old.task_id
    assert expire_key(DEFAULT_TENANT, old.task_id) not in docket.cancelled
    assert [m["text"] for m in await waiting(inbox, key)] == ["first"]
    assert (
        len((await hub.list_tasks(DEFAULT_TENANT, "alice", _query("ops/x"))).tasks) == 1
    )


async def test_a_failed_post_ends_the_displaced_task_too(
    hub: Hub, inbox, records, service, monkeypatch
) -> None:
    """M2: ``claim_pair`` displaced a racing send's task, then the post failed. The
    new task fails unposted and the displaced one, named by no pair now, is ended."""
    await enrol(service)
    old = await mailed(hub, "first")
    real_pair = records.pair

    async def blind(tenant, caller, agent):
        return None  # the early supersede sees nothing: the claim displaces ``old``

    async def broken(self: Inbox, *args: Any, **kwargs: Any):
        raise ConnectionError("down")

    monkeypatch.setattr(records, "pair", blind)
    monkeypatch.setattr(Inbox, "send", broken)
    with pytest.raises(ConnectionError):
        await mailed(hub, "second")
    monkeypatch.setattr(records, "pair", real_pair)
    ended = await records.get(DEFAULT_TENANT, old.task_id)
    assert ended is not None and ended.state == TaskState.CANCELLED
    assert ended.status_message == "superseded by a newer message"
    assert await records.pair(DEFAULT_TENANT, "alice", "ops/x") is None


async def test_a_failed_remember_does_not_fail_the_answer(
    hub: Hub, records, service, monkeypatch, caplog
) -> None:
    """M3: the completing write stands, so the answerer is told it worked."""
    await enrol(service)
    asked = await mailed(hub, "q")

    async def broken(tenant: str, message_id: str, task_id: str) -> None:
        raise ConnectionError("down")

    monkeypatch.setattr(records, "remember_answer", broken)
    answer = await hub.send(
        DEFAULT_TENANT, "ops/x", SendRequest(to="alice", message="done"), wait=0
    )
    assert answer.task_id == asked.task_id and answer.state == TaskState.COMPLETED
    stored = await records.get(DEFAULT_TENANT, asked.task_id)
    assert stored is not None and stored.state == TaskState.COMPLETED
    assert any("remember" in r.getMessage() for r in caplog.records)


async def seconds_left(app, key: str) -> int:
    """The remaining seconds of the store key ``key``: -1 for none, -2 missing."""
    from kubed.mcp.store import Store

    store = await app.resolve(Store)
    conn = await store._conn()
    return await conn.ttl(store._full(key))


async def test_the_pair_and_answer_keys_expire(app, hub: Hub, service) -> None:
    """M9 and I2: a dropped ``ttl=`` would leave a key with no expiry in a persistent
    Redis. ``pair:`` lives ``answer_timeout`` and a minute; ``ans:`` as long as the
    answered record, ``hub.task_ttl``."""
    from kubed.hotline.hub.records import answer_key, pair_key

    await enrol(service)
    asked = await mailed(hub, "q")
    pair = await seconds_left(app, pair_key(DEFAULT_TENANT, "alice", "ops/x"))
    assert 0 < pair <= ANSWER + 60
    answer = await hub.send(
        DEFAULT_TENANT, "ops/x", SendRequest(to="alice", message="done"), wait=0
    )
    assert answer.task_id == asked.task_id
    message_id = next(m.message_id for m in answer.messages if m.role == "agent")
    kept = await seconds_left(app, answer_key(DEFAULT_TENANT, message_id))
    ttl = hub.settings.task_ttl
    assert 0 < kept <= ttl
    assert kept > ttl - 30, "close to hub.task_ttl, not a constant"


async def test_an_answer_is_remembered_past_dockets_redelivery_timeout(
    app, hub: Hub, records, service
) -> None:
    """I2: Docket redelivers a worker's message only after its ``redelivery_timeout``
    (300 s by default, and tunable) and a sweep, so the memory outlives it."""
    from kubed.hotline.hub.records import answer_key

    await enrol(service)
    asked = await mailed(hub, "q")
    request = SendRequest(to="alice", message="done")
    first = await hub.accept(DEFAULT_TENANT, "ops/x", request, task_id="tsk_late")
    assert first.record.task_id == asked.task_id
    assert await seconds_left(app, answer_key(DEFAULT_TENANT, "msg_late")) > 301


@pytest.fixture
async def bare(app):
    """The app's hub with no Docket: it resolves only while a server serves, so
    ``hotline member`` on the store has none."""
    return await app.resolve(Hub)


async def test_a_new_mail_without_a_docket_refuses_before_writing(
    bare: Hub, inbox, service
) -> None:
    from kubed.hotline.domain import NoScheduler

    key, _ = await enrol(service)
    with pytest.raises(NoScheduler):
        await mailed(bare)
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 0
    assert (await bare.list_tasks(DEFAULT_TENANT, "alice", _query("ops/x"))).tasks == []


async def test_a_backend_send_without_a_docket_leaves_no_failed_task(
    bare: Hub,
) -> None:
    from kubed.hotline.domain import NoScheduler

    with pytest.raises(NoScheduler):
        await bare.send(
            DEFAULT_TENANT, "alice", SendRequest(to="assistant", message="hi"), wait=0
        )
    assert (
        await bare.list_tasks(DEFAULT_TENANT, "alice", _query("assistant"))
    ).tasks == []


async def test_a_follow_up_without_a_docket_keeps_the_open_task(
    hub: Hub, docket, inbox, records, service, monkeypatch
) -> None:
    from kubed.hotline.domain import NoScheduler

    key, _ = await enrol(service)
    old = await mailed(hub, "first")

    async def gone() -> Any:
        raise LookupError("Docket")

    monkeypatch.setattr(hub._turns, "_docket", gone)
    monkeypatch.setattr(hub._mail._timers, "_docket", gone)
    with pytest.raises(NoScheduler):
        await mailed(hub, "second")
    stored = await records.get(DEFAULT_TENANT, old.task_id)
    assert stored is not None and stored.state == TaskState.SUBMITTED
    assert await records.pair(DEFAULT_TENANT, "alice", "ops/x") == old.task_id
    assert [m["text"] for m in await waiting(inbox, key)] == ["first"]


async def test_an_answer_without_a_docket_still_works(
    hub: Hub, docket, records, service, monkeypatch
) -> None:
    await enrol(service)
    asked = await mailed(hub, "q")

    async def gone() -> Any:
        raise LookupError("Docket")

    monkeypatch.setattr(hub._turns, "_docket", gone)
    monkeypatch.setattr(hub._mail._timers, "_docket", gone)
    answer = await hub.send(
        DEFAULT_TENANT, "ops/x", SendRequest(to="alice", message="done"), wait=0
    )
    assert answer.task_id == asked.task_id and answer.state == TaskState.COMPLETED


# --- Tenants (TNT-4, MAIL-1, MAIL-4, MAIL-6, MAIL-16) ---


async def a_work_task(hub: Hub, service: Members) -> Any:
    """A mail task as the hub made it, moved by hand into the ``work`` tenant."""
    await join(service)
    sent = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi"), wait=0
    )
    return sent.model_copy(update={"tenant": "work"})


async def test_a_box_is_named_under_its_tenant(hub, inbox, mail, service) -> None:
    record = await a_work_task(hub, service)
    await mail.post(record)
    assert await inbox.size(box_name("work", record.box)) == 1
    assert await inbox.size(box_name("personal", record.box)) == 0
    assert box_name("work", record.box) == f"t:work:{record.box}"


async def test_take_and_ack_in_the_wrong_tenant_get_nothing(
    hub, inbox, mail, service
) -> None:
    work = await service.register("work", Registration(namespace="ops", name="x"))
    await inbox.send(box_name("work", work.member_key), {"task_id": "tsk_gone"})
    with pytest.raises(MemberNotFound):
        await mail.take("personal", work.member_key, work.member_token)
    with pytest.raises(MemberNotFound):
        await mail.ack("personal", work.member_key, work.member_token, ["x"])
    assert await inbox.size(box_name("work", work.member_key)) == 1
    [got] = await mail.take("work", work.member_key, work.member_token)
    assert got["task_id"] == "tsk_gone"


async def test_the_expire_timer_key_and_arguments_carry_the_tenant(
    hub, mail, docket
) -> None:
    await mail.arm("work", "tsk_1", "mbr_1")
    assert [k for k, _ in docket.added] == ["t:work:expire:tsk_1"]
    assert docket.added[0][1] == ("work", "tsk_1", "mbr_1")
    assert expire_key("work", "tsk_1") == "t:work:expire:tsk_1"
    await mail.disarm("personal", "tsk_1")
    assert docket.cancelled == ["t:personal:expire:tsk_1"]
    await mail.disarm("work", "tsk_1")
    assert docket.cancelled[-1] == "t:work:expire:tsk_1"
    assert "t:work:expire:tsk_1" not in docket.timers


async def test_the_timer_fires_in_its_tenant_only(hub, mail, records, service) -> None:
    record = await a_work_task(hub, service)
    mine = record
    theirs = record.model_copy(update={"tenant": "personal"})
    assert await records.create(mine) and await records.create(theirs)
    await mail.expire("work", record.task_id, record.box)
    work = await records.get("work", record.task_id)
    personal = await records.get("personal", record.task_id)
    assert work is not None and work.state == TaskState.FAILED
    assert personal is not None and personal.state == TaskState.SUBMITTED


# --- The sender as displayed (MBR-7, MAIL-2) ---


async def test_a_message_from_a_caller_in_default_is_from_its_bare_name(
    hub: Hub, inbox, service
) -> None:
    key = await join(service)
    await hub.send(
        DEFAULT_TENANT, "default/alice", SendRequest(to="ops/x", message="hi"), wait=0
    )
    [sent] = await waiting(inbox, key)
    assert sent["from"] == "alice"


async def test_a_message_from_another_namespace_keeps_it(
    hub: Hub, inbox, service
) -> None:
    key = await join(service)
    await hub.send(
        DEFAULT_TENANT, "ops/x", SendRequest(to="ops/x", message="hi"), wait=0
    )
    [sent] = await waiting(inbox, key)
    assert sent["from"] == "ops/x"
