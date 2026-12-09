"""What a ``send_message`` result says to read next (MCP-33, #66): the task while it
still works, and ``a2a://inbox/_next`` with a count for a proven member with mail.
Each is a ``resource_link`` and its line of text, after the ``TaskView`` JSON.

Served over in-process HTTP, on both paths: path B with ``Hotline-Tasks: off``, path A
with ``call_tool_task`` (FastMCP's client takes path A unless told off).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import pytest
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import QuickMCP
from kubed.mcp.store import StoreUnavailable

from kubed.hotline.backends import TurnResult
from kubed.hotline.caller import Caller
from kubed.hotline.domain import DEFAULT_TENANT, Registration, TaskState
from kubed.hotline.hub import Hub, Mail, Members
from kubed.hotline.mcp.hints import INBOX_HINT, JSON, NEXT, TASK_HINT
from kubed.hotline.views import TaskView
from tests.fakes import Scripted, completed, pending
from tests.test_inbox import SECRET_URL, headers_of
from tests.test_visibility import joined_member, over_http

pytestmark = pytest.mark.unit

OFF = {"Hotline-Tasks": "off"}
ENDS = 5.0


@pytest.fixture
def served(app, scripted: Scripted) -> QuickMCP:
    """The app, ``scripted`` answering for every agent (as ``test_visibility``'s)."""
    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app.override(OpenAIResponsesBackend, scripted)
    return app


def links_of(result: Any) -> list[Any]:
    return [b for b in result.content if b.type == "resource_link"]


def inbox_line(count: int) -> str:
    return f"{NEXT}: {INBOX_HINT.format(count=count)}"


async def mail_from(app: QuickMCP, sender: str, text: str, to: str = "ops/x") -> str:
    """A message to ``to`` from ``sender``, sent on path B; its task id."""
    async with over_http(app, {"Hotline-Agent": sender, **OFF}) as client:
        sent = await client.call_tool(
            "send_message", {"to": to, "message": text, "wait_seconds": 0}
        )
    return str(sent.structured_content["task_id"])


async def joined_member_named(app: QuickMCP, name: str) -> Any:
    members = await app.resolve(Members)
    return await members.register(
        DEFAULT_TENANT, Registration(namespace="ops", name=name)
    )


async def test_a_task_still_working_ends_with_its_link(served) -> None:
    await joined_member(served)
    async with over_http(served, OFF) as client:
        r = await client.call_tool(
            "send_message", {"to": "ops/x", "message": "hi", "wait_seconds": 0}
        )
    task_id = r.structured_content["task_id"]
    assert r.structured_content["state"] == "submitted"
    [link] = links_of(r)
    assert str(link.uri) == f"a2a://tasks/{task_id}"
    assert link.name == f"tasks/{task_id}"
    assert link.title == "Task"
    assert link.description == TASK_HINT
    assert link.mime_type == JSON
    assert link.annotations.audience == ["assistant"]
    assert len(r.content) == 3
    assert r.content[-1].text == f"a2a://tasks/{task_id}: {TASK_HINT}"
    assert json.loads(r.content[0].text) == r.structured_content


async def test_a_settled_task_has_no_link(served, scripted: Scripted) -> None:
    scripted.results = [completed("hi")]
    async with over_http(served, OFF) as client:
        r = await client.call_tool("send_message", {"to": "assistant", "message": "x"})
    assert r.structured_content["state"] == "completed"
    assert links_of(r) == []
    assert len(r.content) == 1
    assert json.loads(r.content[0].text) == r.structured_content


async def test_path_a_ends_with_the_same_link(served) -> None:
    await joined_member(served)
    async with over_http(served) as client:
        task = await call_tool_task(
            client, "send_message", {"to": "ops/x", "message": "hi", "wait_seconds": 0}
        )
        r = await asyncio.wait_for(task.result(), ENDS)
    task_id = r.structured_content["task_id"]
    [link] = links_of(r)
    assert str(link.uri) == f"a2a://tasks/{task_id}"
    assert r.content[-1].text == f"a2a://tasks/{task_id}: {TASK_HINT}"
    assert json.loads(r.content[0].text) == r.structured_content


async def test_a_member_with_mail_is_told_how_many_wait(
    served, scripted: Scripted
) -> None:
    member = await joined_member(served)
    await mail_from(served, "alice", "a")
    await mail_from(served, "bob", "b")
    scripted.results = [completed("hi")]
    async with over_http(served, {**headers_of(member), **OFF}) as client:
        r = await client.call_tool("send_message", {"to": "assistant", "message": "x"})
    assert r.structured_content["state"] == "completed"
    [link] = links_of(r)
    assert str(link.uri) == NEXT
    assert link.title == "Next message"
    assert link.description == INBOX_HINT.format(count=2)
    assert link.mime_type == JSON
    assert link.annotations.audience == ["assistant"]
    assert r.content[-1].text == inbox_line(2)
    assert inbox_line(2) == (
        f"{NEXT}: 2 more in your inbox; read it until its message is null."
    )


async def test_a_member_s_working_task_is_linked_first(served) -> None:
    member = await joined_member(served)
    await joined_member_named(served, "y")
    await mail_from(served, "alice", "a")
    async with over_http(served, {**headers_of(member), **OFF}) as client:
        r = await client.call_tool(
            "send_message", {"to": "ops/y", "message": "hi", "wait_seconds": 0}
        )
    task_id = r.structured_content["task_id"]
    assert [str(link.uri) for link in links_of(r)] == [f"a2a://tasks/{task_id}", NEXT]
    assert [b.type for b in r.content] == [
        "text",
        "resource_link",
        "text",
        "resource_link",
        "text",
    ]


async def test_what_next_gave_is_not_more(served) -> None:
    """Review Focus 5: the member took its last message with ``_next`` and answers
    it. The count is 0, and the answer's task is completed: no link at all."""
    member = await joined_member(served)
    await mail_from(served, "alice", "a")
    async with over_http(served, {**headers_of(member), **OFF}) as client:
        got = await client.read_resource(NEXT)
        assert json.loads(got[0].text)["message"]["text"] == "a"
        r = await client.call_tool("send_message", {"to": "alice", "message": "done"})
    assert r.structured_content["state"] == "completed"
    assert links_of(r) == []
    assert len(r.content) == 1


async def test_a_member_with_no_mail_gets_no_inbox_link(
    served, scripted: Scripted
) -> None:
    member = await joined_member(served)
    scripted.results = [completed("hi")]
    async with over_http(served, {**headers_of(member), **OFF}) as client:
        r = await client.call_tool("send_message", {"to": "assistant", "message": "x"})
    assert r.structured_content["state"] == "completed"
    assert links_of(r) == []


async def test_a_caller_that_names_a_member_is_not_told_its_mail(
    served, scripted: Scripted, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Focus 2: ``Hotline-Agent: ops/x`` with no key or token names the member
    without proving it, so its box is never counted."""
    await joined_member(served)
    await mail_from(served, "alice", "a")
    asked: list[Any] = []
    real = Hub.unread

    async def spy(self: Hub, *args: Any) -> int:
        asked.append(args)
        return await real(self, *args)

    monkeypatch.setattr(Hub, "unread", spy)
    scripted.results = [completed("hi")]
    async with over_http(served, {"Hotline-Agent": "ops/x", **OFF}) as client:
        r = await client.call_tool("send_message", {"to": "assistant", "message": "x"})
    assert r.structured_content["state"] == "completed"
    assert links_of(r) == []
    assert asked == []


async def test_a_count_that_fails_never_fails_the_send(
    served,
    scripted: Scripted,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Review Focus 1: the send's result goes out without the inbox link, and the
    failure is one WARNING naming its type, never its text."""
    member = await joined_member(served)
    await mail_from(served, "alice", "a")

    async def failing(*_: Any, **__: Any) -> int:
        raise StoreUnavailable(SECRET_URL)

    monkeypatch.setattr(Mail, "unread", failing)
    scripted.results = [completed("hi")]
    caplog.set_level(logging.DEBUG)
    async with over_http(served, {**headers_of(member), **OFF}) as client:
        caplog.clear()
        r = await client.call_tool("send_message", {"to": "assistant", "message": "x"})
        records = list(caplog.records)
    assert r.structured_content["state"] == "completed"
    assert r.structured_content["message"] == "hi"
    assert links_of(r) == []
    assert len(r.content) == 1
    warned = [x for x in records if x.levelno >= logging.WARNING]
    [line] = warned
    assert line.levelno == logging.WARNING and line.exc_info is None
    assert "StoreUnavailable" in line.getMessage()
    for record in records:
        said = record.getMessage()
        assert "user:pass" not in said and "db:6379" not in said
        assert record.exc_info is None or "user:pass" not in str(record.exc_info[1])


async def test_a_cancel_under_the_count_propagates(served, monkeypatch) -> None:
    """A hint never swallows cancellation: only an ``Exception`` is logged away.

    ``CancelledError`` is a ``BaseException``, so this guards against widening the catch, not
    against dropping the explicit re-raise.
    """
    from kubed.hotline.mcp import hints

    async def cancelled(*_: Any, **__: Any) -> int:
        raise asyncio.CancelledError

    monkeypatch.setattr(Hub, "unread", cancelled)
    view = TaskView(
        task_id="tsk_1",
        context_id="ctx_1",
        agent="assistant",
        state=TaskState.COMPLETED,
        message="hi",
        artifacts=[],
        pending_inputs=[],
        status_message=None,
    )
    caller = Caller(agent="ops/x", tenant=DEFAULT_TENANT, bound=True)
    with pytest.raises(asyncio.CancelledError):
        await hints.links(await served.resolve(Hub), caller, view)


@pytest.mark.parametrize("call", ["cancel", "approve", "agent_tool"])
async def test_every_result_carries_the_inbox_link(
    served, scripted: Scripted, call: str
) -> None:
    """A cancel of the member's own task, an approval, and the agents mode's
    ``assistant`` tool each end with the ``_next`` link."""
    member = await joined_member(served)
    await mail_from(served, "alice", "a")
    proof = {**headers_of(member), **OFF}
    if call == "cancel":
        await joined_member_named(served, "y")
        async with over_http(served, proof) as client:
            sent = await client.call_tool(
                "send_message", {"to": "ops/y", "message": "hi", "wait_seconds": 0}
            )
            r = await client.call_tool(
                "send_message",
                {
                    "to": "ops/y",
                    "task_id": sent.structured_content["task_id"],
                    "decision": "cancel",
                },
            )
        assert r.structured_content["state"] == "cancelled"
    elif call == "approve":
        scripted.results = [
            TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("in_1")),
            completed("done"),
        ]
        async with over_http(served, proof) as client:
            asked = await client.call_tool(
                "send_message", {"to": "assistant", "message": "deploy"}
            )
            assert asked.structured_content["state"] == "input_required"
            assert [str(x.uri) for x in links_of(asked)] == [NEXT]
            r = await client.call_tool(
                "send_message",
                {
                    "to": "assistant",
                    "task_id": asked.structured_content["task_id"],
                    "decision": "approve",
                },
            )
        assert r.structured_content["state"] == "completed"
    else:
        scripted.results = [completed("hi")]
        agents = {"Hotline-Tools": "agents", "Hotline-Agents": "assistant", **proof}
        async with over_http(served, agents) as client:
            r = await client.call_tool("assistant", {"message": "x"})
        assert r.structured_content["state"] == "completed"
    assert [str(x.uri) for x in links_of(r)] == [NEXT]
    assert r.content[-1].text == inbox_line(1)


async def test_the_output_schema_is_the_view_s(mcp) -> None:
    async with over_http(mcp) as client:
        tools = {t.name: t for t in await client.list_tools()}
    schema = tools["send_message"].output_schema
    # Registered as the view's own (with its titles); listed with its refs inlined.
    assert schema["title"] == "TaskView"
    assert set(schema["properties"]) == set(TaskView.model_fields)
    assert schema["required"] == TaskView.model_json_schema()["required"]


# A send that was accepted never ends in an error because of its hints (controller
# ruling R1): any link that fails to build leaves the view alone.


class LinkFailed(RuntimeError):
    """A link builder's failure, whose text names a host."""


def failing_task_link(task_id: str) -> Any:
    raise LinkFailed(SECRET_URL)


def warned_once(records: list[logging.LogRecord], kind: str) -> None:
    """One WARNING naming ``kind``, and no record quoting the failure's text."""
    warned = [x for x in records if x.levelno >= logging.WARNING]
    [line] = warned
    assert line.levelno == logging.WARNING and line.exc_info is None
    assert kind in line.getMessage()
    for record in records:
        said = record.getMessage()
        assert "user:pass" not in said and "db:6379" not in said
        assert record.exc_info is None


@pytest.mark.parametrize("path", ["A", "B"])
async def test_a_link_that_fails_to_build_leaves_the_view_alone(
    served,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    path: str,
) -> None:
    from kubed.hotline.mcp import hints

    member = await joined_member(served)
    await joined_member_named(served, "y")
    await mail_from(served, "alice", "a")
    monkeypatch.setattr(hints, "task_link", failing_task_link)
    caplog.set_level(logging.DEBUG)
    sent = {"to": "ops/y", "message": "hi", "wait_seconds": 0}
    headers = headers_of(member)
    if path == "A":
        async with over_http(served, headers) as client:
            caplog.clear()
            task = await call_tool_task(client, "send_message", sent)
            r = await asyncio.wait_for(task.result(), ENDS)
            records = list(caplog.records)
    else:
        async with over_http(served, {**headers, **OFF}) as client:
            caplog.clear()
            r = await client.call_tool("send_message", sent)
            records = list(caplog.records)
    assert not r.is_error
    assert r.structured_content["state"] == "submitted"
    assert links_of(r) == []
    assert len(r.content) == 1
    assert json.loads(r.content[0].text) == r.structured_content
    warned_once(records, "LinkFailed")


async def test_a_cancel_under_a_link_propagates(served, monkeypatch) -> None:
    """R1 guards every link, and still never swallows cancellation.

    Like the count's test, this guards against widening the catch to ``BaseException``.
    """
    from kubed.hotline.mcp import hints

    def cancelled(task_id: str) -> Any:
        raise asyncio.CancelledError

    monkeypatch.setattr(hints, "task_link", cancelled)
    view = TaskView(
        task_id="tsk_1",
        context_id="ctx_1",
        agent="ops/y",
        state=TaskState.SUBMITTED,
        message=None,
        artifacts=[],
        pending_inputs=[],
        status_message=None,
    )
    caller = Caller(agent="ops/x", tenant=DEFAULT_TENANT, bound=True)
    with pytest.raises(asyncio.CancelledError):
        await hints.links(await served.resolve(Hub), caller, view)
