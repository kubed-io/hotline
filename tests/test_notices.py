"""MAIL-22 at the hub, where the timing of a call and a turn is held by the test: a
state that changes while the inline wait returns, a hang-up during the wait, a second
input round, and the notice's wake and lifetime. The backend is ``Scripted`` and
Docket is ``FakeDocket``, so a turn runs only when the test runs it. Takes
``engine``."""

from __future__ import annotations

from typing import Any

import anyio
import pytest
from kubed.mcp.queue import Inbox

from kubed.hotline.backends import TurnResult
from kubed.hotline.config import MembersSettings
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    Message,
    PendingInput,
    Registration,
    SendRequest,
    TaskState,
    TextPart,
    utc_now,
)
from kubed.hotline.hub import Hub, MemberRecords, Members
from kubed.hotline.hub.member_records import box_name, member_key_of
from tests.fakes import until

pytestmark = pytest.mark.unit

T = DEFAULT_TENANT
ALICE = "cluster/alice"


def said(text: str) -> TurnResult:
    reply = Message(
        message_id="msg_r",
        role="agent",
        parts=[TextPart(text=text)],
        created_at=utc_now(),
    )
    return TurnResult(state=TaskState.COMPLETED, message=reply)


def asks(input_id: str) -> TurnResult:
    return TurnResult(
        state=TaskState.INPUT_REQUIRED,
        pending_inputs=[PendingInput(input_id=input_id, kind="approval", prompt="ok?")],
    )


async def joined(app) -> Any:
    members = await app.resolve(Members)
    return await members.register(T, Registration(namespace="cluster", name="alice"))


async def mail(app, key: str) -> list[dict[str, Any]]:
    """Every message in the box, read without taking."""
    inbox = await app.resolve(Inbox)
    return [m for _, m in await inbox.peek(box_name(T, key), 100)]


async def test_a_state_that_changes_while_the_wait_returns_is_mailed(
    app, hub: Hub, scripted
) -> None:
    alice = await joined(app)
    scripted.results = [said("done")]
    a = await hub.accept(
        T, ALICE, SendRequest(to="assistant", message="hi"), bound=True
    )
    # The turn ends while the call is still on its way back with the submitted task.
    await hub.run_turn(T, a.record.task_id, 1, runner="r")
    before = await mail(app, alice.member_key)
    await hub.returned(T, ALICE, a.record.task_id, a.record)
    after = await mail(app, alice.member_key)
    assert before == []
    assert [(m["state"], m["text"]) for m in after] == [("completed", "done")]


async def test_a_state_the_wait_returned_is_not_mailed(app, hub: Hub, scripted) -> None:
    alice = await joined(app)
    scripted.results = [said("done")]
    a = await hub.accept(
        T, ALICE, SendRequest(to="assistant", message="hi"), bound=True
    )
    done = await hub.run_turn(T, a.record.task_id, 1, runner="r")
    await hub.returned(T, ALICE, a.record.task_id, done)
    await hub.returned(T, ALICE, a.record.task_id, done)  # a second return: no more
    assert await mail(app, alice.member_key) == []


async def test_a_send_hung_up_during_its_wait_mails_what_comes_after(
    app, hub: Hub, scripted, docket
) -> None:
    alice = await joined(app)
    scripted.results = [said("late")]
    request = SendRequest(to="assistant", message="hi")
    returned = []

    async def send() -> None:
        returned.append(await hub.send(T, ALICE, request, wait=30, bound=True))

    # Hung up as a client's request is, by a cancel scope: a bare task.cancel() can
    # be dropped on 3.11 by an asyncio.wait_for in redis-py's pool checkout.
    async with anyio.create_task_group() as group:
        group.start_soon(send)
        await until(lambda: docket.added)
        group.cancel_scope.cancel()
    assert returned == []
    [(_, (_, task_id, number))] = docket.added
    await hub.run_turn(T, task_id, number, runner="r")
    assert [(m["task_id"], m["state"]) for m in await mail(app, alice.member_key)] == [
        (task_id, "completed")
    ]


async def test_each_input_round_is_a_notice_of_its_own(
    app, hub: Hub, scripted, docket
) -> None:
    alice = await joined(app)
    scripted.results = [asks("p1"), asks("p2"), said("done")]
    sent = await hub.send(
        T, ALICE, SendRequest(to="assistant", message="hi"), wait=0, bound=True
    )
    await hub.run_turn(T, sent.task_id, 1, runner="r1")
    answer = SendRequest(to="assistant", task_id=sent.task_id, inputs={"p1": True})
    await hub.send(T, ALICE, answer, wait=0, bound=True)
    await hub.run_turn(T, sent.task_id, 2, runner="r2")
    got = await mail(app, alice.member_key)
    assert [
        (m["state"], [p["input_id"] for p in m["pending_inputs"]]) for m in got
    ] == [
        ("input_required", ["p1"]),
        ("input_required", ["p2"]),
    ]


async def test_a_notice_wakes_an_absent_member_and_lives_as_mail(
    app, hub: Hub, scripted, monkeypatch
) -> None:
    alice = await joined(app)
    members = await app.resolve(Members)
    inbox = await app.resolve(Inbox)
    sends: list[dict[str, Any]] = []
    real = inbox.send

    async def spy(box: str, message: Any, **kwargs: Any) -> str:
        sends.append(kwargs)
        return await real(box, message, **kwargs)

    monkeypatch.setattr(inbox, "send", spy)
    scripted.results = [said("done")]
    sent = await hub.send(
        T, ALICE, SendRequest(to="assistant", message="hi"), wait=0, bound=True
    )
    await members.leave(T, alice.member_key, alice.member_token)
    await hub.run_turn(T, sent.task_id, 1, runner="r")
    wake = await members.wake_of(T, "cluster", "alice")
    ttl = (await app.resolve(MembersSettings)).mail_ttl
    assert [(s["ttl"], s["max_age"]) for s in sends] == [(ttl, ttl)]
    assert wake is not None
    assert (wake.state, wake.attempt) == ("pending", 1)


async def session(app, member_id: str, title: str) -> Any:
    members = await app.resolve(Members)
    return await members.register(
        T,
        Registration(
            namespace="cluster", member_id=member_id, harness="claude", title=title
        ),
    )


async def test_a_notice_wakes_its_sender_under_its_new_name(
    app, hub: Hub, scripted
) -> None:
    members = await app.resolve(Members)
    first = await session(app, "claude:a", "Fix the docs")
    scripted.results = [said("done")]
    sent = await hub.send(
        T,
        first.address,
        SendRequest(to="assistant", message="hi"),
        wait=0,
        bound=True,
        member_key=first.member_key,
    )
    renamed = await session(app, "claude:a", "Ship the docs")
    taker = await session(app, "claude:c", "Fix the docs")
    await members.leave(T, renamed.member_key, renamed.member_token)
    await hub.run_turn(T, sent.task_id, 1, runner="r")
    wake = await app.resolve(MemberRecords)
    woken = await wake.wake(T, renamed.member_key)
    assert renamed.member_key == first.member_key
    assert taker.address == first.address != renamed.address
    assert woken is not None and woken.agent == renamed.address
    assert await wake.wake(T, taker.member_key) is None
    assert await mail(app, taker.member_key) == []
    assert [m["state"] for m in await mail(app, renamed.member_key)] == ["completed"]


async def test_a_sender_whose_record_expired_gets_no_notice(
    app, hub: Hub, scripted, store
) -> None:
    alice = await joined(app)
    scripted.results = [said("done")]
    sent = await hub.send(
        T, ALICE, SendRequest(to="assistant", message="hi"), wait=0, bound=True
    )
    await store.delete(member_key_of(T, alice.member_key))  # its record_ttl ran out
    await hub.run_turn(T, sent.task_id, 1, runner="r")
    records = await app.resolve(MemberRecords)
    assert await mail(app, alice.member_key) == []
    assert await records.wake(T, alice.member_key) is None
