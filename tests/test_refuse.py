"""Refusing a mail task (MAIL-35): it ends ``rejected`` with the reason, its message
leaves its box and its expiry is disarmed. ``Hub.cancel`` disarms it too (MAIL-16)."""

from __future__ import annotations

import asyncio

import pytest
from kubed.mcp.queue import Inbox

from kubed.hotline.domain import (
    DEFAULT_TENANT,
    SendRequest,
    TaskNotFound,
    TaskState,
    TaskTerminal,
)
from kubed.hotline.domain.commands import RefuseRequest
from kubed.hotline.hub import Hub, Inboxes, Mail
from kubed.hotline.hub.mail import expire_key
from kubed.hotline.hub.records import box_name

pytestmark = pytest.mark.unit

T = DEFAULT_TENANT
REASON = "not for me"


@pytest.fixture
def app(state):
    return state(mail={"inbox_ttl": 120, "answer_timeout": 60})


async def enrol(app, name: str = "x", namespace: str = "ops") -> str:
    """The name's inbox, made; its address."""
    address = f"{namespace}/{name}"
    await (await app.resolve(Inboxes)).touch(T, address)
    return address


async def mailed(hub: Hub, text: str = "hi", **kwargs):
    return await hub.send(
        T, "alice", SendRequest(to="ops/x", message=text), wait=0, **kwargs
    )


async def in_box(app, inbox_address: str) -> list[str]:
    inbox = await app.resolve(Inbox)
    return [m["task_id"] for _, m in await inbox.peek(box_name(T, inbox_address), 100)]


async def test_a_refused_message_ends_rejected_with_its_reason(
    app, hub: Hub, records
) -> None:
    await enrol(app)
    asked = await mailed(hub)
    refused = await hub.refuse(
        T, RefuseRequest(task_id=asked.task_id, reason=REASON), subject="", sender=None
    )
    assert refused.state == TaskState.REJECTED
    assert refused.status_message == REASON
    assert refused.pending_inputs == []
    stored = await records.get(T, asked.task_id)
    assert stored is not None and stored.state == TaskState.REJECTED


@pytest.mark.parametrize("taken", [False, True], ids=["before_a_take", "after_a_take"])
async def test_a_refused_message_leaves_its_box_taken_or_not(
    app, hub: Hub, taken: bool
) -> None:
    box = await enrol(app)
    mail = await app.resolve(Mail)
    kept = await mailed(hub, "keep")
    asked = await mailed(hub, "refuse me")
    if taken:
        await mail.next(T, box)
    assert await in_box(app, box) == (
        [asked.task_id] if taken else [kept.task_id, asked.task_id]
    )
    await hub.refuse(
        T, RefuseRequest(task_id=asked.task_id, reason=REASON), subject="", sender=None
    )
    assert await in_box(app, box) == ([] if taken else [kept.task_id])
    given, _ = await mail.next(T, box)
    assert given is None if taken else given.task_id == kept.task_id


async def test_refusing_disarms_the_expiry(app, hub: Hub, docket) -> None:
    await enrol(app)
    asked = await mailed(hub)
    await hub.refuse(
        T, RefuseRequest(task_id=asked.task_id, reason=REASON), subject="", sender=None
    )
    assert docket.cancelled == [expire_key(T, asked.task_id)]


async def test_a_refused_task_leaves_its_open_list(app, hub: Hub, records) -> None:
    await enrol(app)
    asked = await mailed(hub)
    assert [r.task_id for r in await records.open_tasks(T, "alice", "ops/x")] == [
        asked.task_id
    ]
    await hub.refuse(
        T, RefuseRequest(task_id=asked.task_id, reason=REASON), subject="", sender=None
    )
    assert await records.open_tasks(T, "alice", "ops/x") == []
    fresh = await mailed(hub, "again")
    assert fresh.task_id != asked.task_id and fresh.state == TaskState.SUBMITTED


async def test_an_ended_task_or_a_second_refusal_is_task_terminal(
    app, hub: Hub, records
) -> None:
    await enrol(app)
    asked = await mailed(hub)
    request = RefuseRequest(task_id=asked.task_id, reason=REASON)
    await hub.refuse(T, request, subject="", sender=None)
    with pytest.raises(TaskTerminal):
        await hub.refuse(T, request, subject="", sender=None)
    stored = await records.get(T, asked.task_id)
    assert stored is not None and stored.status_message == REASON
    expired = await mailed(hub, "late")
    await hub.cancel(T, "alice", expired.task_id)
    with pytest.raises(TaskTerminal):
        await hub.refuse(
            T,
            RefuseRequest(task_id=expired.task_id, reason=REASON),
            subject="",
            sender=None,
        )


async def test_an_ended_task_keeps_its_message_when_refused(app, hub: Hub) -> None:
    box = await enrol(app)
    asked = await mailed(hub)
    await hub.cancel(T, "alice", asked.task_id)
    with pytest.raises(TaskTerminal):
        await hub.refuse(
            T,
            RefuseRequest(task_id=asked.task_id, reason=REASON),
            subject="",
            sender=None,
        )
    assert await in_box(app, box) == [asked.task_id]


async def test_an_unknown_id_a_key_unsafe_id_or_a_turn_task_is_not_found(
    app, hub: Hub, docket
) -> None:
    await enrol(app)
    turn = await hub.send(T, "alice", SendRequest(to="assistant", message="hi"), wait=0)
    for task_id in (turn.task_id, "tsk_nothing", "a b/../c"):
        with pytest.raises(TaskNotFound) as seen:
            await hub.refuse(
                T,
                RefuseRequest(task_id=task_id, reason=REASON),
                subject="",
                sender=None,
            )
        assert str(seen.value) == f"Task '{task_id}' not found."
    assert docket.cancelled == []


@pytest.mark.parametrize("round_", range(6))
async def test_a_refusal_racing_an_answer_ends_one_way(
    app, hub: Hub, records, racy, round_
) -> None:
    await enrol(app)
    asked = await mailed(hub)
    results = await asyncio.gather(
        hub.refuse(
            T,
            RefuseRequest(task_id=asked.task_id, reason=REASON),
            subject="",
            sender=None,
        ),
        hub.send(
            T,
            "ops/x",
            SendRequest(to="alice", message="done", task_id=asked.task_id),
            wait=0,
        ),
        return_exceptions=True,
    )
    failed = [r for r in results if isinstance(r, BaseException)]
    assert len(failed) == 1 and isinstance(failed[0], TaskTerminal)
    stored = await records.get(T, asked.task_id)
    assert stored is not None
    assert stored.state == (
        TaskState.COMPLETED if results[0] is failed[0] else TaskState.REJECTED
    )


async def test_cancelling_a_mail_task_disarms_its_expiry(app, hub: Hub, docket) -> None:
    await enrol(app)
    asked = await mailed(hub)
    await hub.cancel(T, "alice", asked.task_id)
    assert docket.cancelled == [expire_key(T, asked.task_id)]
