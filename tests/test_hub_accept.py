"""The hub takes a message or an answer (MCP-9, STA-3, STA-10), each send a task of
its own (MAIL-32), and reads a caller's tasks (MCP-10, MCP-18, STA-5)."""

from __future__ import annotations

import asyncio
import time
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from kubed.mcp.store import StoreConflict

from kubed.hotline.domain import (
    DEFAULT_TENANT,
    TERMINAL_STATES,
    AgentOffline,
    ContextNotFound,
    ContextRecord,
    DataPart,
    InvalidRequest,
    Message,
    PendingInput,
    Person,
    Selection,
    SendRequest,
    TaskNotAcceptingInput,
    TaskNotFound,
    TaskQuery,
    TaskRecord,
    TaskState,
    TaskTerminal,
    TextPart,
    UnknownAgent,
    new_id,
    utc_now,
)
from kubed.hotline.hub import Accepted, Inboxes
from kubed.hotline.hub.hub import message_id_for, turn_of
from kubed.hotline.hub.records import box_name
from tests.conftest import UNKEYABLE

pytestmark = pytest.mark.unit


def user(text: str, message_id: str | None = None) -> Message:
    return Message(
        message_id=message_id or new_id("msg"),
        role="user",
        parts=[TextPart(text=text)],
        created_at=utc_now(),
    )


def task(**overrides: Any) -> TaskRecord:
    now = utc_now()
    fields: dict[str, Any] = {
        "tenant": DEFAULT_TENANT,
        "task_id": "tsk_x",
        "context_id": "ctx_1",
        "agent": "default/assistant",
        "caller": "alice",
        "state": TaskState.SUBMITTED,
        "messages": [user("first")],
        "created_at": now,
        "updated_at": now,
    }
    return TaskRecord(**{**fields, **overrides})


def pending(*ids: str) -> list[PendingInput]:
    return [PendingInput(input_id=i, kind="approval", prompt="May I?") for i in ids]


def ago(seconds: float) -> str:
    then = datetime.now(UTC) - timedelta(seconds=seconds)
    return then.isoformat(timespec="microseconds").replace("+00:00", "Z")


def carried() -> str:
    return f"tsk_{uuid4().hex}"


# The turn number and the request's message.


def test_message_id_for_follows_the_request_id() -> None:
    assert message_id_for("tsk_0123abcd") == "msg_0123abcd"
    fresh = message_id_for(None)
    assert fresh.startswith("msg_") and len(fresh) == len("msg_") + 32


def test_turn_of_counts_user_messages() -> None:
    first, answer = user("hi", "msg_1"), user("ok", "msg_2")
    agent = Message(
        message_id="msg_a", role="agent", parts=[TextPart(text="?")], created_at="t"
    )
    record = task(messages=[first, agent, answer])
    assert turn_of(record, "msg_1") == 1
    assert turn_of(record, "msg_2") == 2
    assert turn_of(record, "msg_a") is None
    assert turn_of(record, "msg_none") is None


# clamp_wait (MCP-10).


async def test_clamp_wait(hub) -> None:
    assert hub.clamp_wait(None) == 30.0
    assert hub.clamp_wait(-1) == 0
    assert hub.clamp_wait(500) == 90.0
    assert hub.clamp_wait(12) == 12


# A new task.


async def test_a_new_task_is_submitted_with_its_message(hub, records) -> None:
    accepted = await hub.accept(
        DEFAULT_TENANT, "alice", SendRequest(to="assistant", message="hello")
    )
    assert isinstance(accepted, Accepted)
    assert accepted.turn == 1
    record = accepted.record
    assert (record.state, record.turn, record.caller) == (
        TaskState.SUBMITTED,
        0,
        "alice",
    )
    assert record.agent == "default/assistant"
    assert record.backend_state == {}
    assert record.queue, "a backend entry queues by default (BCK-31)"
    [message] = record.messages
    assert message.role == "user"
    assert message.parts == [TextPart(text="hello")]
    assert await records.get(DEFAULT_TENANT, record.task_id) == record
    ctx = await records.context(DEFAULT_TENANT, "alice", "assistant", record.context_id)
    assert ctx is not None and ctx.latest_task_id == record.task_id


async def test_a_carried_id_names_the_task_and_its_message(hub) -> None:
    tid = carried()
    accepted = await hub.accept(
        DEFAULT_TENANT, "alice", SendRequest(to="assistant", message="hi"), task_id=tid
    )
    assert accepted.record.task_id == tid
    assert accepted.record.messages[0].message_id == message_id_for(tid)


async def test_a_new_task_holds_no_cursor_until_its_turn_is_claimed(
    hub, records
) -> None:
    old = task(task_id="tsk_old", state=TaskState.COMPLETED)
    await records.create(old)
    await records.put_context(
        DEFAULT_TENANT,
        "alice",
        "assistant",
        "ctx_1",
        ContextRecord(
            latest_task_id="tsk_old", backend_cursor="resp_1", updated_at=utc_now()
        ),
    )
    accepted = await hub.accept(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", message="more", context_id="ctx_1"),
    )
    assert accepted.record.context_id == "ctx_1"
    assert accepted.record.backend_state == {}
    ctx = await records.context(DEFAULT_TENANT, "alice", "assistant", "ctx_1")
    assert ctx is not None
    assert (ctx.latest_task_id, ctx.backend_cursor) == (
        accepted.record.task_id,
        "resp_1",
    )


# MCP-9's refusals.


async def test_an_unknown_agent_is_refused(hub) -> None:
    with pytest.raises(UnknownAgent) as refused:
        await hub.accept(
            DEFAULT_TENANT, "alice", SendRequest(to="nobody", message="hi")
        )
    assert str(refused.value) == (
        "Unknown agent 'nobody'. Available agents: assistant. "
        "Chats' inboxes take mail too. Read a2a://agents/_index.md to see them all."
    )


async def test_accept_is_scoped(hub, records) -> None:
    with pytest.raises(UnknownAgent) as refused:
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", message="hi"),
            scope=Selection.parse("other"),
        )
    assert str(refused.value) == (
        "Unknown agent 'assistant'. Available agents in this session's "
        "Hotline-Agents selection: none. Read a2a://agents/_index.md to inspect."
    )
    assert (
        await hub.list_tasks(DEFAULT_TENANT, "alice", TaskQuery(agent="assistant"))
    ).tasks == []


async def test_an_offline_agent_is_refused(hub) -> None:
    with pytest.raises(AgentOffline) as refused:
        await hub.accept(
            DEFAULT_TENANT, "alice", SendRequest(to="reviewer", message="hi")
        )
    assert str(refused.value) == "Agent 'reviewer' is currently offline."


@pytest.mark.parametrize(
    "fields", [{}, {"task_id": "tsk_x"}], ids=["nothing", "a-task-alone"]
)
async def test_neither_message_nor_inputs_is_refused(
    hub, fields: dict[str, str]
) -> None:
    with pytest.raises(InvalidRequest) as refused:
        await hub.accept(DEFAULT_TENANT, "alice", SendRequest(to="assistant", **fields))
    assert str(refused.value) == "send_message needs a message, or inputs with task_id."


async def test_inputs_without_a_task_are_refused(hub) -> None:
    with pytest.raises(InvalidRequest) as refused:
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", inputs={"call-1": True}),
        )
    assert str(refused.value) == (
        "inputs requires task_id: it answers a task's pending inputs."
    )


@pytest.mark.parametrize(
    "owner", [{"caller": "bob"}, {"agent": "default/other"}], ids=["caller", "agent"]
)
async def test_another_callers_or_agents_task_is_not_found(
    hub, records, owner: dict[str, str]
) -> None:
    await records.create(
        task(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("call-1"), **owner)
    )
    with pytest.raises(TaskNotFound) as refused:
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", task_id="tsk_x", inputs={"call-1": True}),
        )
    assert str(refused.value) == "Task 'tsk_x' not found."


async def test_a_missing_task_is_not_found(hub) -> None:
    with pytest.raises(TaskNotFound) as refused:
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", task_id="tsk_x", message="hi"),
        )
    assert str(refused.value) == "Task 'tsk_x' not found."


@pytest.mark.parametrize("now", [TaskState.COMPLETED, TaskState.WORKING])
async def test_a_terminal_or_working_task_takes_no_input(
    hub, records, now: TaskState
) -> None:
    await records.create(task(state=now))
    with pytest.raises(TaskNotAcceptingInput) as refused:
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", task_id="tsk_x", inputs={"call-1": True}),
        )
    assert str(refused.value) == (
        f"Task 'tsk_x' is {now.value} and takes no input. Send your message now "
        "with context_id='ctx_1' and without task_id: it becomes a task of its own "
        "in this conversation."
    )


@pytest.mark.parametrize("now", sorted(TERMINAL_STATES, key=str))
async def test_a_message_to_a_finished_task_is_task_terminal(
    hub, records, now: TaskState
) -> None:
    await records.create(task(state=now))
    with pytest.raises(TaskTerminal) as refused:
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", task_id="tsk_x", inputs={"call-1": True}),
        )
    assert isinstance(refused.value, TaskNotAcceptingInput)
    assert str(refused.value) == (
        f"Task 'tsk_x' is {now.value} and takes no input. Send your message now "
        "with context_id='ctx_1' and without task_id: it becomes a task of its own "
        "in this conversation."
    )


async def test_a_message_to_a_working_task_is_not_terminal(hub, records) -> None:
    await records.create(task(state=TaskState.WORKING))
    with pytest.raises(TaskNotAcceptingInput) as refused:
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", task_id="tsk_x", inputs={"call-1": True}),
        )
    assert not isinstance(refused.value, TaskTerminal)


def question(input_id: str, *options: str) -> PendingInput:
    return PendingInput(
        input_id=input_id, kind="question", prompt="Which?", options=list(options)
    )


async def test_a_bare_reply_accepts_every_pending_input(hub, records) -> None:
    """MCP-35: a reply without inputs answers each pending input, an approval with
    true and a question with the message."""
    await records.create(
        task(
            state=TaskState.INPUT_REQUIRED,
            pending_inputs=[*pending("call-1", "call-2"), question("q")],
        )
    )
    accepted = await hub.accept(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", task_id="tsk_x", message="hi"),
    )
    assert accepted.record.state == TaskState.WORKING
    assert accepted.record.messages[-1].parts == [
        DataPart(data={"inputs": {"call-1": True, "call-2": True, "q": "hi"}}),
        TextPart(text="hi"),
    ]


@pytest.mark.parametrize(
    ("message", "accepted"), [("y", True), ("z", False)], ids=["an-option", "not-one"]
)
async def test_a_bare_reply_answers_a_choice_only_with_an_option(
    hub, records, message: str, accepted: bool
) -> None:
    await records.create(
        task(state=TaskState.INPUT_REQUIRED, pending_inputs=[question("q", "x", "y")])
    )
    request = SendRequest(to="assistant", task_id="tsk_x", message=message)
    if accepted:
        taken = await hub.accept(DEFAULT_TENANT, "alice", request)
        assert taken.record.messages[-1].parts[0] == DataPart(
            data={"inputs": {"q": "y"}}
        )
        return
    with pytest.raises(InvalidRequest) as refused:
        await hub.accept(DEFAULT_TENANT, "alice", request)
    assert str(refused.value) == "Input 'q' takes one of 'x', 'y'."


@pytest.mark.parametrize(
    ("inputs", "text"),
    [
        ({"call-1": "yes"}, "Input 'call-1' takes true or false."),
        ({"call-1": True, "c": "z"}, "Input 'c' takes one of 'x', 'y'."),
        ({"c": True}, "Input 'c' takes one of 'x', 'y'."),
        ({"q": ""}, "Input 'q' takes text."),
        ({"q": False}, "Input 'q' takes text."),
    ],
)
async def test_a_value_that_doesnt_fit_is_refused(
    hub, records, inputs: dict, text: str
) -> None:
    """MCP-35: every value must fit its input's schema, checked before anything is
    written."""
    await records.create(
        task(
            state=TaskState.INPUT_REQUIRED,
            pending_inputs=[*pending("call-1"), question("c", "x", "y"), question("q")],
        )
    )
    with pytest.raises(InvalidRequest) as refused:
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", task_id="tsk_x", inputs=inputs),
        )
    assert str(refused.value) == text
    got = await records.get(DEFAULT_TENANT, "tsk_x")
    assert got is not None and len(got.messages) == 1


@pytest.mark.parametrize(
    "inputs", [{"call-9": False}, {"call-1": True, "call-9": False}, {}]
)
async def test_an_input_that_isnt_pending_is_refused(
    hub, records, inputs: dict
) -> None:
    await records.create(
        task(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("call-1", "call-2"))
    )
    with pytest.raises(InvalidRequest) as refused:
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", task_id="tsk_x", inputs=inputs),
        )
    assert str(refused.value) == (
        "Task 'tsk_x' has pending inputs call-1, call-2: pass inputs with those keys."
    )
    got = await records.get(DEFAULT_TENANT, "tsk_x")
    assert got is not None and len(got.messages) == 1


async def test_a_missing_context_is_refused(hub) -> None:
    with pytest.raises(ContextNotFound) as refused:
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", message="hi", context_id="ctx_9"),
        )
    assert str(refused.value) == (
        "Context 'ctx_9' not found for agent 'assistant'; "
        "omit context_id to start a new conversation."
    )


@pytest.mark.parametrize("task_id", UNKEYABLE)
async def test_an_answer_to_an_id_no_key_can_hold_is_not_found(
    hub, asked, task_id: str
) -> None:
    """Dr K on PR #39: refused as a missing task before the store is asked."""
    with pytest.raises(TaskNotFound) as refused:
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", task_id=task_id, inputs={"call-1": True}),
        )
    assert str(refused.value) == f"Task '{task_id}' not found."
    assert asked == []


@pytest.mark.parametrize("context_id", UNKEYABLE)
async def test_a_context_id_no_key_can_hold_is_not_found(
    hub, asked, context_id: str
) -> None:
    """As a missing conversation, before the store is asked."""
    with pytest.raises(ContextNotFound) as refused:
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", message="hi", context_id=context_id),
        )
    assert str(refused.value) == (
        f"Context '{context_id}' not found for agent 'assistant'; "
        "omit context_id to start a new conversation."
    )
    assert asked == []


async def test_a_second_message_in_a_busy_conversation_is_its_own_task(
    hub, records
) -> None:
    await records.create(task(state=TaskState.WORKING))
    await records.put_context(
        DEFAULT_TENANT,
        "alice",
        "assistant",
        "ctx_1",
        ContextRecord(latest_task_id="tsk_x", updated_at=utc_now()),
    )
    second = await hub.accept(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", message="hi", context_id="ctx_1"),
    )
    assert second.record.task_id != "tsk_x"
    assert second.record.context_id == "ctx_1"
    first = await records.get(DEFAULT_TENANT, "tsk_x")
    assert first is not None and first.state == TaskState.WORKING


async def test_an_answer_makes_the_task_working_with_its_inputs(hub, records) -> None:
    await records.create(
        task(
            state=TaskState.INPUT_REQUIRED,
            pending_inputs=pending("call-1"),
            status_message="May I?",
        )
    )
    accepted = await hub.accept(
        DEFAULT_TENANT,
        "alice",
        SendRequest(
            to="assistant",
            task_id="tsk_x",
            inputs={"call-1": True},
            message="go ahead",
        ),
    )
    assert accepted.turn == 2
    record = accepted.record
    assert (record.state, record.status_message) == (TaskState.WORKING, None)
    answer = record.messages[-1]
    assert answer.role == "user"
    assert answer.parts == [
        DataPart(data={"inputs": {"call-1": True}}),
        TextPart(text="go ahead"),
    ]
    assert await records.get(DEFAULT_TENANT, "tsk_x") == record


async def test_an_answer_without_a_message_carries_only_its_inputs(
    hub, records
) -> None:
    await records.create(
        task(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("call-1", "call-2"))
    )
    accepted = await hub.accept(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", task_id="tsk_x", inputs={"call-2": False}),
    )
    assert accepted.record.messages[-1].parts == [
        DataPart(data={"inputs": {"call-2": False}})
    ]


async def test_an_answer_that_finds_the_task_moved_on_is_refused(
    hub, records, monkeypatch
) -> None:
    """The state is checked again in the write: a change between the read and the
    write refuses the answer."""
    await records.create(
        task(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("call-1"))
    )
    real = records.update

    async def cancelled_first(tenant, task_id, change):
        await real(
            tenant,
            task_id,
            lambda old: old.model_copy(update={"state": TaskState.CANCELLED}),
        )
        return await real(tenant, task_id, change)

    monkeypatch.setattr(records, "update", cancelled_first)
    with pytest.raises(TaskNotAcceptingInput, match="is cancelled and takes no input"):
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", task_id="tsk_x", inputs={"call-1": True}),
        )


# Redelivery (STA-10).


async def test_a_redelivered_new_task_returns_the_record_unchanged(
    hub, records
) -> None:
    tid = carried()
    request = SendRequest(to="assistant", message="hello")
    first = await hub.accept(DEFAULT_TENANT, "alice", request, task_id=tid)
    second = await hub.accept(DEFAULT_TENANT, "alice", request, task_id=tid)
    assert second == first
    assert (second.turn, second.record.version) == (1, first.record.version)
    page = await records.list(
        DEFAULT_TENANT,
        "alice",
        TaskQuery(agent="assistant", context_id=first.record.context_id),
    )
    assert [t.task_id for t in page.tasks] == [tid]


async def test_a_redelivered_new_task_of_another_caller_is_not_found(hub) -> None:
    tid = carried()
    await hub.accept(
        DEFAULT_TENANT, "bob", SendRequest(to="assistant", message="hi"), task_id=tid
    )
    with pytest.raises(TaskNotFound, match=f"Task '{tid}' not found."):
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", message="hi"),
            task_id=tid,
        )


async def test_a_redelivered_answer_is_found_by_its_message(hub, records) -> None:
    await records.create(
        task(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("call-1"))
    )
    request = SendRequest(to="assistant", task_id="tsk_x", inputs={"call-1": True})
    rid = carried()
    first = await hub.accept(DEFAULT_TENANT, "alice", request, task_id=rid)
    assert first.record.state == TaskState.WORKING
    second = await hub.accept(DEFAULT_TENANT, "alice", request, task_id=rid)
    assert second.turn == 2
    assert second.record == first.record
    assert first.record.messages[-1].message_id == message_id_for(rid)


async def test_accept_retries_a_store_conflict_on_create(
    hub, records, monkeypatch
) -> None:
    real = records.create
    calls: list[str] = []

    async def flaky(record):
        calls.append(record.task_id)
        if len(calls) == 1:
            raise StoreConflict("lost")
        return await real(record)

    monkeypatch.setattr(records, "create", flaky)
    accepted = await hub.accept(
        DEFAULT_TENANT, "alice", SendRequest(to="assistant", message="hi")
    )
    assert len(calls) == 2
    assert await records.get(DEFAULT_TENANT, accepted.record.task_id) == accepted.record


# Each send is a task of its own (MAIL-32).


@pytest.mark.usefixtures("racy")
async def test_two_sends_racing_on_one_conversation_are_both_accepted(
    hub, records
) -> None:
    old = task(task_id="tsk_old", state=TaskState.COMPLETED)
    await records.create(old)
    await records.put_context(
        DEFAULT_TENANT,
        "alice",
        "assistant",
        "ctx_1",
        ContextRecord(latest_task_id="tsk_old", updated_at=utc_now()),
    )
    accepted = await asyncio.gather(
        *(
            hub.accept(
                DEFAULT_TENANT,
                "alice",
                SendRequest(to="assistant", message=m, context_id="ctx_1"),
            )
            for m in ("a", "b")
        )
    )
    ids = [a.record.task_id for a in accepted]
    assert len(set(ids)) == 2
    ctx = await records.context(DEFAULT_TENANT, "alice", "assistant", "ctx_1")
    assert ctx is not None and ctx.latest_task_id in ids
    page = await records.list(
        DEFAULT_TENANT, "alice", TaskQuery(agent="assistant", context_id="ctx_1")
    )
    assert sorted(t.task_id for t in page.tasks) == sorted(["tsk_old", *ids])


async def test_a_claim_without_its_task_holds_nothing(hub, records) -> None:
    await records.put_context(
        DEFAULT_TENANT,
        "alice",
        "assistant",
        "ctx_1",
        ContextRecord(latest_task_id="tsk_gone", updated_at=ago(0)),
    )
    accepted = await hub.accept(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", message="hi", context_id="ctx_1"),
    )
    assert accepted.turn == 1
    ctx = await records.context(DEFAULT_TENANT, "alice", "assistant", "ctx_1")
    assert ctx is not None and ctx.latest_task_id == accepted.record.task_id


async def test_a_redelivery_whose_create_died_after_its_claim_is_accepted(
    hub, records
) -> None:
    tid = carried()
    await records.put_context(
        DEFAULT_TENANT,
        "alice",
        "assistant",
        "ctx_1",
        ContextRecord(latest_task_id=tid, updated_at=utc_now()),
    )
    accepted = await hub.accept(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", message="hi", context_id="ctx_1"),
        task_id=tid,
    )
    assert (accepted.record.task_id, accepted.turn) == (tid, 1)
    assert await records.get(DEFAULT_TENANT, tid) == accepted.record


# Reading a caller's tasks (MCP-18, STA-5, A2A-13).


async def test_get_and_wait_refuse_another_callers_task(hub, records) -> None:
    await records.create(task(caller="bob"))
    assert (await hub.get(DEFAULT_TENANT, "bob", "tsk_x")).caller == "bob"
    with pytest.raises(TaskNotFound, match=r"^Task 'tsk_x' not found\.$"):
        await hub.get(DEFAULT_TENANT, "alice", "tsk_x")
    with pytest.raises(TaskNotFound, match=r"^Task 'tsk_x' not found\.$"):
        await hub.wait(DEFAULT_TENANT, "alice", "tsk_x", timeout=5)
    with pytest.raises(TaskNotFound, match=r"^Task 'tsk_missing' not found\.$"):
        await hub.get(DEFAULT_TENANT, "alice", "tsk_missing")


async def test_every_id_kubed_mcps_store_would_refuse_is_not_found(hub, asked) -> None:
    """Hotline's rule matches the store's: each whitespace or control character
    below U+3001, inside an id, is refused before the store is asked."""
    refused = [
        c
        for c in map(chr, range(0x3001))
        if c.isspace() or unicodedata.category(c) == "Cc"
    ]
    assert len(refused) > 60
    for c in refused:
        task_id = f"tsk{c}x"
        with pytest.raises(TaskNotFound) as missing:
            await hub.get(DEFAULT_TENANT, "alice", task_id)
        assert str(missing.value) == f"Task '{task_id}' not found."
    assert asked == []


async def test_wait_returns_on_a_change(hub, records) -> None:
    await records.create(task(state=TaskState.WORKING))
    start = time.monotonic()
    waiter = asyncio.create_task(hub.wait(DEFAULT_TENANT, "alice", "tsk_x", timeout=60))
    try:
        await asyncio.sleep(0.2)
        await records.progress(DEFAULT_TENANT, "tsk_x", "half")
        got = await waiter
    finally:
        waiter.cancel()
    assert (got.version, got.status_message) == (1, "half")
    assert time.monotonic() - start < 20  # not the minute it was given


async def test_wait_after_a_version_it_has_seen_returns_at_once(hub, records) -> None:
    await records.create(task(state=TaskState.WORKING))
    await records.progress(DEFAULT_TENANT, "tsk_x", "half")
    start = time.monotonic()
    got = await hub.wait(DEFAULT_TENANT, "alice", "tsk_x", after=0, timeout=60)
    assert got.version == 1
    assert time.monotonic() - start < 20


async def test_list_tasks_is_the_records_list(hub, records) -> None:
    await records.create(task(task_id="tsk_a"))
    await records.create(task(task_id="tsk_b", caller="bob"))
    query = TaskQuery(agent="assistant")
    page = await hub.list_tasks(DEFAULT_TENANT, "alice", query)
    assert page == await records.list(DEFAULT_TENANT, "alice", query)
    assert [t.task_id for t in page.tasks] == ["tsk_a"]


# Fix round 1.


async def test_require_comes_before_the_request_checks(hub) -> None:
    with pytest.raises(UnknownAgent, match=r"^Unknown agent 'nobody'\."):
        await hub.accept(DEFAULT_TENANT, "alice", SendRequest(to="nobody"))


async def test_a_redelivered_new_task_after_its_context_moved_on_is_returned(
    hub, records
) -> None:
    tid = carried()
    first = await hub.accept(
        DEFAULT_TENANT, "alice", SendRequest(to="assistant", message="hi"), task_id=tid
    )
    c = first.record.context_id
    newer = task(task_id="tsk_newer", context_id=c, state=TaskState.WORKING)
    await records.create(newer)
    claimed = await records.claim_context(
        DEFAULT_TENANT, "alice", "assistant", c, task_id="tsk_newer", expected=tid
    )
    assert claimed
    again = await hub.accept(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", message="hi", context_id=c),
        task_id=tid,
    )
    assert again == first
    assert again.turn == 1


async def test_an_answer_whose_input_was_answered_meanwhile_is_refused(
    hub, records, monkeypatch
) -> None:
    """The input is checked again in the write: an input that stopped being pending
    between the read and the write refuses the answer, listing what is pending."""
    await records.create(
        task(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("call-1"))
    )
    real = records.update

    async def replaced_first(tenant, task_id, change):
        await real(
            tenant,
            task_id,
            lambda old: old.model_copy(update={"pending_inputs": pending("call-2")}),
        )
        return await real(tenant, task_id, change)

    monkeypatch.setattr(records, "update", replaced_first)
    with pytest.raises(InvalidRequest) as refused:
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", task_id="tsk_x", inputs={"call-1": True}),
        )
    assert str(refused.value) == (
        "Task 'tsk_x' has pending inputs call-2: pass inputs with those keys."
    )
    got = await records.get(DEFAULT_TENANT, "tsk_x")
    assert got is not None
    assert got.state == TaskState.INPUT_REQUIRED
    assert len(got.messages) == 1, "the answer was not appended"


# Mail to an inbox (MAIL-23, MAIL-27).


@pytest.fixture
def sent(monkeypatch) -> list[tuple[str, Any, Any]]:
    """Each ``Inbox.send``'s box and lifetimes; the send goes on to the real one."""
    from kubed.mcp.queue import Inbox

    seen: list[tuple[str, Any, Any]] = []
    real = Inbox.send

    async def spy(self: Inbox, box: str, message: Any, **kw: Any) -> str:
        seen.append((box, kw.get("ttl"), kw.get("max_age")))
        return await real(self, box, message, **kw)

    monkeypatch.setattr(Inbox, "send", spy)
    return seen


async def mail_to_docs(app, hub) -> Accepted:
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "docs")
    return await hub.accept(
        DEFAULT_TENANT, "default/alice", SendRequest(to="docs", message="hi")
    )


async def test_mail_to_an_inbox_waits_in_its_box(app, hub, records, sent) -> None:
    a = await mail_to_docs(app, hub)
    assert (a.record.state, a.record.box) == (TaskState.SUBMITTED, "default/docs")
    assert sent == [(box_name("default", "default/docs"), 604800, 43200)]
    waiting = await records.inbox_mail(DEFAULT_TENANT, "default/docs")
    assert [r.task_id for r in waiting] == [a.record.task_id]


async def test_mail_to_an_unknown_name_is_an_unknown_agent(
    app, hub, records, docket, sent
) -> None:
    with pytest.raises(UnknownAgent):
        await hub.accept(
            DEFAULT_TENANT, "default/alice", SendRequest(to="nobody", message="hi")
        )
    page = await hub.list_tasks(DEFAULT_TENANT, "alice", TaskQuery(agent="nobody"))
    assert (page.tasks, sent, docket.added) == ([], [], [])
    assert not await (await app.resolve(Inboxes)).exists(DEFAULT_TENANT, "nobody")


async def test_an_ended_mail_task_leaves_its_inbox_list(app, hub, records) -> None:
    a = await mail_to_docs(app, hub)
    done = await hub.accept(
        DEFAULT_TENANT,
        "default/docs",
        SendRequest(to="alice", message="pong", task_id=a.record.task_id),
    )
    assert done.record.state == TaskState.COMPLETED
    assert await records.inbox_mail(DEFAULT_TENANT, "default/docs") == []


async def test_an_answer_keeps_the_first_sender(app, hub, records) -> None:
    """DOM-8: the sender is written when the task is made, never by an answer."""
    dana, eve = (
        Person(subject="u-1", username="dana"),
        Person(subject="u-2", username="eve"),
    )
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "docs")
    mail = await hub.accept(
        DEFAULT_TENANT,
        "default/alice",
        SendRequest(to="docs", message="hi"),
        sender=dana,
    )
    answered = await hub.accept(
        DEFAULT_TENANT,
        "default/docs",
        SendRequest(to="alice", message="pong", task_id=mail.record.task_id),
        sender=eve,
    )
    await records.create(
        task(
            state=TaskState.INPUT_REQUIRED,
            pending_inputs=pending("call-1"),
            sender=dana,
        )
    )
    resumed = await hub.accept(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", task_id="tsk_x", inputs={"call-1": True}),
        sender=eve,
    )
    assert answered.record.state == TaskState.COMPLETED
    assert (mail.record.sender, answered.record.sender, resumed.record.sender) == (
        dana,
        dana,
        dana,
    )
