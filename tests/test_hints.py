"""What a ``send_message`` result says to read next (MCP-33, #66): the task while it
still works, as a ``resource_link`` and its line of text, after the ``TaskView``
JSON.

Served over in-process HTTP, on both paths: path B with ``Hotline-Tasks: off``, path A
with ``call_tool_task`` (FastMCP's client takes path A unless told off). Path A holds a
task until it settles (MCP-12), so it returns one still working only when the hub stops:
these tests close the bus under its hold (``closed``).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import pytest
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import QuickMCP
from kubed.mcp.bus import Bus

from kubed.hotline.domain import DEFAULT_TENANT, TaskState
from kubed.hotline.hub import Inboxes
from kubed.hotline.mcp.hints import JSON, TASK_HINT
from kubed.hotline.views import TaskView
from tests.fakes import Scripted, closed, completed
from tests.test_inbox import SECRET_URL
from tests.test_visibility import over_http

pytestmark = pytest.mark.unit

OFF = {"Hotline-Tasks": "off"}
ENDS = 5.0


@pytest.fixture
def served(app, scripted: Scripted) -> QuickMCP:
    """The app, ``scripted`` answering for every agent (as ``test_visibility``'s)."""
    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app.override(OpenAIResponsesBackend, scripted)
    return app


async def inboxed(app: QuickMCP) -> None:
    """The inbox of ``ops/x``, where a send waits as mail."""
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "ops/x")


def links_of(result: Any) -> list[Any]:
    return [b for b in result.content if b.type == "resource_link"]


async def test_a_task_still_working_ends_with_its_link(served) -> None:
    await inboxed(served)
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


async def test_path_a_ends_with_the_same_link(
    served, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Path A returns the task working when the bus closes under its hold (the hub
    stopping), and its result ends with the same link."""
    await inboxed(served)
    async with over_http(served) as client:
        monkeypatch.setattr(Bus, "wait_for", closed)
        task = await call_tool_task(
            client, "send_message", {"to": "ops/x", "message": "hi", "wait_seconds": 0}
        )
        r = await asyncio.wait_for(task.result(), ENDS)
    task_id = r.structured_content["task_id"]
    [link] = links_of(r)
    assert str(link.uri) == f"a2a://tasks/{task_id}"
    assert r.content[-1].text == f"a2a://tasks/{task_id}: {TASK_HINT}"
    assert json.loads(r.content[0].text) == r.structured_content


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

    await inboxed(served)
    monkeypatch.setattr(hints, "task_link", failing_task_link)
    caplog.set_level(logging.DEBUG)
    sent = {"to": "ops/x", "message": "hi", "wait_seconds": 0}
    if path == "A":
        # Working only as the bus closes under its hold (the hub stopping).
        async with over_http(served) as client:
            monkeypatch.setattr(Bus, "wait_for", closed)
            caplog.clear()
            task = await call_tool_task(client, "send_message", sent)
            r = await asyncio.wait_for(task.result(), ENDS)
            # The hold's own warning that the bus closed is not the link's.
            records = [
                x
                for x in caplog.records
                if "bus closed under a hold" not in x.getMessage()
            ]
    else:
        async with over_http(served, OFF) as client:
            caplog.clear()
            r = await client.call_tool("send_message", sent)
            records = list(caplog.records)
    assert not r.is_error
    assert r.structured_content["state"] == "submitted"
    assert links_of(r) == []
    assert len(r.content) == 1
    assert json.loads(r.content[0].text) == r.structured_content
    warned_once(records, "LinkFailed")


async def test_a_cancel_under_a_link_propagates(monkeypatch) -> None:
    """R1 guards every link, and still never swallows cancellation.

    ``CancelledError`` is a ``BaseException``, so this guards against widening the catch
    to ``BaseException``.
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
    with pytest.raises(asyncio.CancelledError):
        await hints.links(view)


def view_of(state: TaskState, own: str | None) -> TaskView:
    return TaskView(
        task_id="tsk_1",
        context_id="ctx_1",
        agent="ops/y",
        state=state,
        message=None,
        artifacts=[],
        pending_inputs=[],
        status_message=own,
    )


H = "Still working; read a2a://tasks/tsk_1?wait=30 for completion."


@pytest.mark.parametrize(
    ("state", "own", "shown"),
    [
        (TaskState.WORKING, None, H),
        (
            TaskState.SUBMITTED,
            "waiting for the tasks before it in this conversation",
            "waiting for the tasks before it in this conversation. " + H,
        ),
        (TaskState.WORKING, "halfway?", "halfway? " + H),
        (TaskState.WORKING, "done!", "done! " + H),
        (TaskState.WORKING, "step 2.", "step 2. " + H),
        (TaskState.WORKING, "halfway\n  ", "halfway. " + H),
        (TaskState.WORKING, "   ", H),
        (TaskState.INPUT_REQUIRED, "approve the deploy", "approve the deploy"),
        (TaskState.COMPLETED, "ok", "ok"),
    ],
)
def test_a_running_task_s_own_status_comes_before_the_hint(
    state: TaskState, own: str | None, shown: str
) -> None:
    """MCP-13, MCP-18: the hint follows the task's own status, trimmed, with one stop
    between; a task waiting for an input (MCP-11) or ended shows its own alone."""
    from kubed.hotline.mcp.hints import still_working

    assert still_working(view_of(state, own)).status_message == shown
