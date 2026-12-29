"""Mail that settles without an answer of its own: a message that needs none ends when
it is taken (MAIL-43), and one answer may cover several from one sender (MAIL-44)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastmcp.exceptions import ToolError
from kubed.mcp.bus import Bus
from kubed.mcp.protocol import types

from kubed.hotline.domain import (
    DEFAULT_TENANT,
    InvalidRequest,
    SendRequest,
    TaskRecord,
    TaskState,
    TaskTerminal,
)
from kubed.hotline.hub import Hub, Inboxes, Mail, TaskRecords
from kubed.hotline.hub.mail import expire_key
from kubed.hotline.mcp import tools
from tests.fakes import CALLER_ID, wire
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, serving, stored
from tests.test_mail_e2e import build, opened, outcomes, take
from tests.test_visibility import over_http

pytestmark = pytest.mark.unit

BOX, ASKER = "ops/x", "default/alice"


@pytest.fixture
async def mail(app, hub: Hub, docket) -> Mail:
    """The app's ``Mail``, with an inbox for each name used and its timers wired."""
    found = await app.resolve(Mail)
    wire(docket, hub, found)
    inboxes = await app.resolve(Inboxes)
    for name in (BOX, ASKER, "default/bob"):
        await inboxes.touch(DEFAULT_TENANT, name)
    return found


async def sent(
    hub: Hub, text: str = "hi", caller: str = ASKER, to: str = BOX, **fields: Any
) -> TaskRecord:
    """A send of ``caller``'s that its call returned at once (MAIL-34)."""
    record = await hub.send(
        DEFAULT_TENANT, caller, SendRequest(to=to, message=text, **fields), wait=0
    )
    await hub.returned(DEFAULT_TENANT, caller, record)
    return record


async def answered(hub: Hub, task_id: str, *others: str, to: str = "alice") -> Any:
    return await hub.accept(
        DEFAULT_TENANT,
        BOX,
        SendRequest(to=to, message="done", task_id=task_id, also_answers=list(others)),
    )


async def held(records: TaskRecords, task_id: str) -> TaskRecord:
    record = await records.get(DEFAULT_TENANT, task_id)
    assert record is not None
    return record


# --- Mail that needs no answer (MAIL-43) ---


async def test_mail_that_needs_no_answer_completes_when_taken(
    app, hub: Hub, mail: Mail, records, docket
) -> None:
    record = await sent(hub, needs_answer=False)
    key = expire_key(DEFAULT_TENANT, record.task_id)
    assert (record.state, key in docket.timers) == (TaskState.SUBMITTED, True)
    message, waiting = await mail.next(DEFAULT_TENANT, BOX)
    assert message is not None and waiting == 0
    assert (message.task_id, message.needs_answer) == (record.task_id, False)
    ended = await held(records, record.task_id)
    assert (ended.state, ended.status_message) == (TaskState.COMPLETED, "read")
    assert key not in docket.timers
    # Its sender asked for nothing back: no outcome, and no row left to answer.
    assert await outcomes(app, ASKER) == []
    assert await mail.listing(DEFAULT_TENANT, BOX) == []
    with pytest.raises(TaskTerminal):
        await answered(hub, record.task_id)


async def test_mail_that_needs_no_answer_and_is_never_read_fails(
    app, hub: Hub, mail: Mail, records, docket
) -> None:
    record = await sent(hub, needs_answer=False)
    await docket.fire(expire_key(DEFAULT_TENANT, record.task_id))
    ended = await held(records, record.task_id)
    assert ended.status_message == "not read by ops/x"
    assert await outcomes(app, ASKER) == [(record.task_id, TaskState.FAILED)]


async def test_looking_at_it_settles_nothing(hub: Hub, mail: Mail, records) -> None:
    record = await sent(hub, needs_answer=False)
    seen = await mail.message(DEFAULT_TENANT, BOX, record.task_id)
    assert seen is not None and seen.needs_answer is False
    assert (await held(records, record.task_id)).state == TaskState.SUBMITTED
    # Its reader may still answer it, while it waits.
    done = await answered(hub, record.task_id)
    assert done.record.state == TaskState.COMPLETED


async def test_an_ordinary_message_says_it_needs_an_answer(
    hub: Hub, mail: Mail
) -> None:
    await sent(hub)
    message, _ = await mail.next(DEFAULT_TENANT, BOX)
    assert message is not None and message.needs_answer is True


async def test_a_send_that_needs_no_answer_never_waits(
    hub: Hub, mail: Mail, monkeypatch
) -> None:
    async def never(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("it waited")

    monkeypatch.setattr(Bus, "wait_for", never)
    ask = SendRequest(to=BOX, message="fyi", needs_answer=False)
    record = await hub.send(DEFAULT_TENANT, ASKER, ask, wait=30)
    assert record.state == TaskState.SUBMITTED


async def test_a_configured_agent_refuses_the_flag(hub: Hub, docket) -> None:
    with pytest.raises(InvalidRequest) as refused:
        await sent(hub, to="assistant", needs_answer=False)
    assert str(refused.value) == (
        "Agent 'assistant' always answers: needs_answer=false is for an inbox."
    )
    assert docket.added == []


# --- One answer for several messages (MAIL-44) ---


async def test_one_answer_covers_several_messages(
    app, hub: Hub, mail: Mail, records, docket
) -> None:
    """The issue's three questions, one taken, one still waiting."""
    first, second, third = [await sent(hub, text) for text in ("a", "b", "c")]
    await mail.next(DEFAULT_TENANT, BOX)
    a = await answered(hub, first.task_id, second.task_id, third.task_id)
    assert (a.record.task_id, a.answered) == (first.task_id, True)
    assert (a.covered, a.uncovered) == ((second.task_id, third.task_id), ())
    for other in (second, third):
        ended = await held(records, other.task_id)
        assert ended.state == TaskState.COMPLETED
        assert ended.status_message == f"answered in task '{first.task_id}'"
    assert await outcomes(app, ASKER) == [
        (r.task_id, TaskState.COMPLETED) for r in (first, second, third)
    ]
    assert docket.timers == {}
    # Each sender's outcome says where the answer is.
    given = [(await mail.next(DEFAULT_TENANT, ASKER))[0] for _ in range(3)]
    assert [g.text for g in given if g is not None] == [
        "done",
        f"answered in task '{first.task_id}'",
        f"answered in task '{first.task_id}'",
    ]
    # Nothing covered is given to a reader any more.
    message, waiting = await mail.next(DEFAULT_TENANT, BOX)
    assert (message, waiting) == (None, 0)


async def bad_ids(hub: Hub, kind: str) -> str:
    """An id that is no open message of ``ops/x``'s from alice."""
    if kind == "another sender's":
        return (await sent(hub, caller="default/bob")).task_id
    if kind == "another inbox's":
        return (await sent(hub, to="bob")).task_id
    if kind == "the receiver's own":
        return (await sent(hub, caller=BOX, to="alice")).task_id
    if kind == "a turn":
        return (await sent(hub, to="assistant")).task_id
    if kind == "ended":
        record = await sent(hub)
        await hub.cancel(DEFAULT_TENANT, ASKER, record.task_id)
        return record.task_id
    return {"unknown": "tsk_none", "no key": "a b", "empty": ""}[kind]


@pytest.mark.parametrize(
    "kind",
    [
        "another sender's",
        "another inbox's",
        "the receiver's own",
        "a turn",
        "ended",
        "unknown",
        "no key",
        "empty",
    ],
)
async def test_one_bad_id_refuses_the_whole_answer(
    hub: Hub, mail: Mail, records, kind: str
) -> None:
    first, second = await sent(hub, "a"), await sent(hub, "b")
    bad = await bad_ids(hub, kind)
    before = await records.get(DEFAULT_TENANT, bad) if bad.startswith("tsk") else None
    with pytest.raises(InvalidRequest) as refused:
        await answered(hub, first.task_id, second.task_id, bad)
    assert str(refused.value) == (
        f"Not open messages to you from 'alice': '{bad}'. Nothing was answered."
    )
    for record in (first, second):
        assert (await held(records, record.task_id)).state == TaskState.SUBMITTED
    # A turn runs meanwhile, where there is a worker, and moves by itself.
    if before is not None and kind != "a turn":
        assert await records.get(DEFAULT_TENANT, bad) == before


async def test_the_task_itself_and_a_repeat_are_named_once(
    hub: Hub, mail: Mail
) -> None:
    first, second = await sent(hub, "a"), await sent(hub, "b")
    a = await answered(
        hub, first.task_id, first.task_id, second.task_id, second.task_id
    )
    assert (a.covered, a.uncovered) == ((second.task_id,), ())


@pytest.mark.parametrize("fields", [{}, {"task_id": "tsk_none"}])
async def test_covering_needs_an_answer(hub: Hub, mail: Mail, records, fields) -> None:
    other = await sent(hub)
    with pytest.raises(InvalidRequest) as refused:
        await hub.accept(
            DEFAULT_TENANT,
            BOX,
            SendRequest(
                to="alice", message="new", also_answers=[other.task_id], **fields
            ),
        )
    assert str(refused.value) == (
        "also_answers goes with task_id, a message in your inbox that you answer."
    )
    assert (await held(records, other.task_id)).state == TaskState.SUBMITTED


async def test_a_new_message_settles_none_of_the_open_ones(
    hub: Hub, mail: Mail, records
) -> None:
    """No guess (#193): a message without ``task_id`` leaves each question open."""
    first = await sent(hub)
    await sent(hub, caller=BOX, to="alice")
    assert (await held(records, first.task_id)).state == TaskState.SUBMITTED


async def test_one_that_ends_meanwhile_is_reported_and_the_answer_stands(
    hub: Hub, mail: Mail, records, monkeypatch
) -> None:
    """The sender cancels the second between the check and the write."""
    first, second, third = [await sent(hub, text) for text in ("a", "b", "c")]
    real = hub._complete

    async def then_cancelled(*args: Any) -> Any:
        done = await real(*args)
        await hub.cancel(DEFAULT_TENANT, ASKER, second.task_id)
        return done

    monkeypatch.setattr(hub, "_complete", then_cancelled)
    a = await answered(hub, first.task_id, second.task_id, third.task_id)
    assert a.record.state == TaskState.COMPLETED
    assert (a.covered, a.uncovered) == ((third.task_id,), (second.task_id,))
    assert (await held(records, second.task_id)).state == TaskState.CANCELLED


async def test_an_answer_delivered_again_covers_what_the_first_did_not(
    hub: Hub, mail: Mail, records, monkeypatch
) -> None:
    """A worker that died between the answer and the tasks it covers."""
    first, second = await sent(hub, "a"), await sent(hub, "b")
    again = SendRequest(
        to="alice",
        message="done",
        task_id=first.task_id,
        also_answers=[second.task_id],
    )

    async def died(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("gone")

    with monkeypatch.context() as broken:
        broken.setattr(hub, "_cover", died)
        with pytest.raises(RuntimeError):
            await hub.accept(DEFAULT_TENANT, BOX, again, task_id="tsk_once")
    assert (await held(records, second.task_id)).state == TaskState.SUBMITTED
    for _ in range(2):
        a = await hub.accept(DEFAULT_TENANT, BOX, again, task_id="tsk_once")
        assert (a.answered, a.covered, a.uncovered) == (True, (second.task_id,), ())
    assert (await held(records, second.task_id)).state == TaskState.COMPLETED


@pytest.mark.usefixtures("racy")
async def test_two_answers_that_cover_each_others_task_settle_each_once(
    hub: Hub, mail: Mail, records
) -> None:
    for _ in range(6):
        first, second = await sent(hub, "a"), await sent(hub, "b")
        ids = (first.task_id, second.task_id)
        async with asyncio.timeout(ENDS):
            await asyncio.gather(
                answered(hub, *ids),
                answered(hub, *reversed(ids)),
                return_exceptions=True,
            )
        ended = [await held(records, i) for i in ids]
        assert [r.state for r in ended] == [TaskState.COMPLETED] * 2


# --- Through the MCP door ---


async def test_the_door_returns_at_once_and_says_nothing_is_to_wait_for(engine) -> None:
    """A tasks client too: no MCP task is made, so nothing is polled."""
    app = build(engine)
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        docs = await opened(app, "default/docs@.other")
        ask = {"to": "docs", "message": "restarted", "needs_answer": False}
        async with asyncio.timeout(ENDS / 2):  # under the wait of ``config``
            result = await client.session.call_tool(
                "send_message", ask, allow_claimed=True
            )
        assert isinstance(result, types.CallToolResult)  # not a CreateTaskResult
        view = result.structured_content
        assert view["state"] == "submitted"
        assert view["status_message"] == (
            "Delivered: it needs no answer, and completes when it is read."
        )
        assert [c.type for c in result.content] == ["text"]
        task = f"a2a://tasks/{view['task_id']}"
        read = json.loads((await client.read_resource(task))[0].text)
        assert read["status_message"] == view["status_message"]
        [message] = await take(app, docs)
        assert message["needs_answer"] is False
        ended = await stored(app, view["task_id"], CALLER_ID)
    assert (ended.state, ended.status_message) == (TaskState.COMPLETED, "read")


async def test_the_result_names_what_the_answer_covered(app, hub, mail) -> None:
    mine = "default/tester@.other"
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, mine)
    first, second, third = [await sent(hub, t, to="tester") for t in ("a", "b", "c")]
    async with over_http(app) as client:
        rows = (await client.read_resource("a2a://inbox/_index.md"))[0].text
        ask = {"to": "alice", "message": "done", "task_id": first.task_id}
        both = [second.task_id, third.task_id]
        result = await client.call_tool("send_message", {**ask, "also_answers": both})
        with pytest.raises(ToolError, match="Nothing was answered"):
            fourth = await sent(hub, "d", to="tester")
            await client.call_tool(
                "send_message",
                {**ask, "task_id": fourth.task_id, "also_answers": both},
            )
    assert "submitted, needs no answer" not in rows
    assert result.structured_content["status_message"] == (
        f"This answered task '{first.task_id}' from 'alice'; it is completed with "
        f"your message. It also covers '{second.task_id}', '{third.task_id}'."
    )
    assert tools.UNCOVERED.format(ids="'t'") == (
        " Not settled: 't', which ended meanwhile or couldn't be written."
    )


async def test_a_row_says_a_message_needs_no_answer(app, hub, mail) -> None:
    mine = "default/tester@.other"
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, mine)
    record = await sent(hub, to="tester", needs_answer=False)
    async with over_http(app) as client:
        rows = (await client.read_resource("a2a://inbox/_index.md"))[0].text
    assert f"(task {record.task_id}, submitted, needs no answer)" in rows


async def test_only_an_inboxs_own_tool_takes_the_two_arguments(app, hub, mail) -> None:
    """MCP-26: a configured agent always answers, so its tool doesn't offer them."""
    headers = {"Hotline-Tools": "agents", "Hotline-Agents": "assistant,ops/x"}
    async with over_http(app, headers) as client:
        listed = {
            t.name: t.input_schema["properties"] for t in await client.list_tools()
        }
    both = {"needs_answer", "also_answers"}
    assert both.isdisjoint(listed["assistant"])
    assert both <= set(listed["x"])


async def test_a_stock_a2a_send_wants_an_answer(engine) -> None:
    """A2A has no such field: its mail is taken as ever (A2A-18)."""
    from tests.a2a_sdk import a2a_client, a2a_send

    app = build(engine)
    async with serving(app, OpenAIMock()) as served, asyncio.timeout(ENDS):
        docs = await opened(app, "default/docs@.other")
        _, client = await a2a_client(served.http, "docs", polling=True)
        await a2a_send(client, "hi")
        [message] = await take(app, docs)
    assert message["needs_answer"] is True
