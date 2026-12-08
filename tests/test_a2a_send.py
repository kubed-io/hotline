"""A2A 1.0's SendMessage: the message read, the blocking wait, and #35's split once
the hub accepted the send (A2A-9)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from time import monotonic
from typing import Any

import httpx2
import pytest
from kubed.mcp import QuickMCP
from kubed.mcp.store import StoreConflict, StoreUnavailable

from kubed.hotline.a2a import errors
from kubed.hotline.backends import TurnResult
from kubed.hotline.domain import DEFAULT_TENANT, SendRequest, TaskQuery, TaskState
from kubed.hotline.hub import Hub, TaskRecords
from kubed.hotline.main import create_app
from tests.a2a_client import rpc
from tests.conftest import AGENTS, BACKENDS
from tests.fakes import completed, pending, wire
from tests.test_hub_cancel import hang_up, held, hung_up

pytestmark = pytest.mark.unit

ONLY = "SendMessage reads text parts and one decision data part."
ONE_DECISION = "SendMessage takes one decision part."


def message(*parts: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """SendMessage's params: a user message of ``parts``, ``hello`` by default."""
    return {
        "message": {
            "messageId": "m1",
            "role": "ROLE_USER",
            "parts": list(parts) or [{"text": "hello"}],
            **fields,
        }
    }


def decision(**data: Any) -> dict[str, Any]:
    return {"data": data, "mediaType": "application/json"}


@pytest.fixture
def settings() -> dict[str, Any]:
    """The app's ``hub`` section; a test parametrizes it to change it."""
    return {}


@pytest.fixture
def app(engine, settings) -> QuickMCP:
    return create_app(
        {**engine, "hub": settings, "backends": BACKENDS, "agents": AGENTS}
    )


@pytest.fixture
async def http(app, hub) -> AsyncIterator[httpx2.AsyncClient]:
    """A client of ``app``, made once ``hub`` has put its fakes in."""
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def error_of(answer: httpx2.Response) -> tuple[int, str]:
    assert answer.status_code == 200
    body = answer.json()
    assert set(body) == {"jsonrpc", "id", "error"}, body
    return body["error"]["code"], body["error"]["message"]


def task_in(answer: httpx2.Response) -> dict[str, Any]:
    """The task of a SendMessage answer, which is always ``{"task": ...}``."""
    assert answer.status_code == 200
    body = answer.json()
    assert set(body) == {"jsonrpc", "id", "result"}, body
    assert set(body["result"]) == {"task"}, body["result"]
    return body["result"]["task"]


async def tasks_of(hub: Hub) -> list[str]:
    page = await hub.list_tasks(
        DEFAULT_TENANT, "default/a2a", TaskQuery(agent="assistant")
    )
    return [r.task_id for r in page.tasks]


def asking(*ids: str) -> TurnResult:
    return TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending(*ids))


# --- The blocking send ---


@pytest.mark.parametrize(
    "configuration",
    [
        pytest.param(None, id="none"),
        pytest.param({}, id="empty"),  # a2a-sdk always sends one
        pytest.param({"acceptedOutputModes": ["text/plain"]}, id="modes"),
    ],
)
async def test_a_blocking_send_returns_the_finished_task(
    http, hub, docket, scripted, configuration: dict | None
) -> None:
    wire(docket, hub)
    scripted.results = [completed("hi")]
    params = message()
    if configuration is not None:
        params["configuration"] = configuration
    task = task_in(await rpc(http, "SendMessage", params))
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert task["history"][-1]["role"] == "ROLE_AGENT"
    assert task["history"][-1]["parts"] == [{"text": "hi"}]
    assert task["history"][0]["parts"] == [{"text": "hello"}]
    # The hub mints the stored message's id: the client's is read and ignored.
    assert task["history"][0]["messageId"] != "m1"
    assert scripted.sent == ["hello"]
    assert await tasks_of(hub) == [task["id"]]


async def test_text_parts_are_joined(http, hub, docket, scripted) -> None:
    wire(docket, hub)
    scripted.results = [completed()]
    params = message({"text": "one"}, {"text": "two", "mediaType": "text/plain"})
    task_in(await rpc(http, "SendMessage", params))
    assert scripted.sent == ["one\ntwo"]


@pytest.mark.parametrize("settings", [{"max_wait": 0.3, "default_wait": 0.1}])
async def test_a_blocking_send_returns_after_max_wait(
    http, hub, docket, scripted
) -> None:
    """Review Focus 2: a slow agent's send answers with the task still working once
    ``hub.max_wait`` has passed, and the turn goes on to finish."""
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed("late")]
    started = monotonic()
    async with asyncio.timeout(2):
        answer = await rpc(http, "SendMessage", message())
    took = monotonic() - started
    task = task_in(answer)
    assert task["status"]["state"] == "TASK_STATE_WORKING"
    assert took >= 0.3

    scripted.gate.set()
    async with asyncio.timeout(2):
        await asyncio.gather(*docket.tasks.values())
        got = await rpc(http, "GetTask", {"id": task["id"]})
    assert got.json()["result"]["status"]["state"] == "TASK_STATE_COMPLETED"
    assert scripted.sent == ["hello"]


async def test_return_immediately(http, hub, docket, scripted) -> None:
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed()]
    params = {**message(), "configuration": {"returnImmediately": True}}
    async with asyncio.timeout(2):
        task = task_in(await rpc(http, "SendMessage", params))
    assert task["status"]["state"] in ("TASK_STATE_SUBMITTED", "TASK_STATE_WORKING")

    scripted.gate.set()
    async with asyncio.timeout(2):
        await asyncio.gather(*docket.tasks.values())
        got = await rpc(http, "GetTask", {"id": task["id"]})
    assert got.json()["result"]["status"]["state"] == "TASK_STATE_COMPLETED"
    assert scripted.sent == ["hello"]


async def test_history_length_applies_to_the_answer(
    http, hub, docket, scripted
) -> None:
    wire(docket, hub)
    scripted.results = [completed("hi"), completed("again")]
    params = {**message(), "configuration": {"historyLength": 1}}
    task = task_in(await rpc(http, "SendMessage", params))
    assert [m["role"] for m in task["history"]] == ["ROLE_AGENT"]

    none = {**message(), "configuration": {"historyLength": 0}}
    assert "history" not in task_in(await rpc(http, "SendMessage", none))

    negative = {**message(), "configuration": {"historyLength": -1}}
    answer = await rpc(http, "SendMessage", negative)
    assert error_of(answer) == (-32602, "historyLength must be 0 or more.")
    assert scripted.sent == ["hello", "hello"]


# --- Approvals ---


async def test_a_send_stops_at_input_required(http, hub, docket, scripted) -> None:
    wire(docket, hub)
    scripted.results = [asking("call-1")]
    task = task_in(await rpc(http, "SendMessage", message()))
    assert task["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
    data = [p["data"] for p in task["status"]["message"]["parts"] if "data" in p]
    assert [d["inputId"] for d in data] == ["call-1"]


async def test_an_answer_without_a_decision_names_the_decision_part(
    http, hub, docket, scripted
) -> None:
    wire(docket, hub)
    scripted.results = [asking("call-1")]
    first = task_in(await rpc(http, "SendMessage", message()))
    params = message({"text": "yes"}, taskId=first["id"])
    assert error_of(await rpc(http, "SendMessage", params)) == (
        -32602,
        f"Task '{first['id']}' is waiting on input call-1: "
        "answer it with a decision data part.",
    )


async def test_a_decision_for_an_input_not_pending_names_input_id(
    http, hub, docket, scripted
) -> None:
    wire(docket, hub)
    scripted.results = [asking("a", "b")]
    first = task_in(await rpc(http, "SendMessage", message()))
    params = message(decision(decision="approve"), taskId=first["id"])
    assert error_of(await rpc(http, "SendMessage", params)) == (
        -32602,
        f"Task '{first['id']}' has pending inputs a, b: pass inputId, one of them.",
    )


@pytest.mark.parametrize(
    ("given", "answered"),
    [
        pytest.param(
            [{"data": {"decision": "approve", "inputId": "call-1"}}],
            ("call-1", True, None),
            id="approve",
        ),
        pytest.param(
            [decision(decision="reject", inputId="call-1", message="ok")],
            ("call-1", False, "ok"),
            id="its-message",
        ),
        pytest.param(
            [{"text": "too risky"}, decision(decision="reject")],
            ("call-1", False, "too risky"),
            id="the-text",
        ),
        pytest.param(
            [{"text": "ignored"}, decision(decision="approve", message="ok")],
            ("call-1", True, "ok"),
            id="its-message-first",
        ),
        pytest.param(
            [{"text": "too risky"}, decision(decision="reject", message="")],
            ("call-1", False, "too risky"),
            id="an-empty-message-is-unset",
        ),
        pytest.param(
            [decision(decision="approve", message="")],
            ("call-1", True, None),
            id="an-empty-message-and-no-text",
        ),
    ],
)
async def test_a_decision_part_answers(
    http, hub, docket, scripted, given: list[dict], answered: tuple
) -> None:
    """A decision's ``message`` is the reason; without one, or with an empty one
    (unset, as an empty id is), the joined text parts are, or None."""
    wire(docket, hub)
    scripted.results = [asking("call-1"), completed("done")]
    first = task_in(await rpc(http, "SendMessage", message()))

    params = message(*given, taskId=first["id"])
    task = task_in(await rpc(http, "SendMessage", params))
    assert task["id"] == first["id"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert scripted.answered == [answered]


# --- Conversations ---


async def test_a_message_to_a_finished_task_is_32004(
    http, hub, docket, scripted, records
) -> None:
    wire(docket, hub)
    scripted.results = [completed("hi")]
    done = task_in(await rpc(http, "SendMessage", message()))
    added = len(docket.added)
    params = message(taskId=done["id"])
    assert error_of(await rpc(http, "SendMessage", params)) == (
        -32004,
        f"Task '{done['id']}' is completed and takes no input. "
        f"Send with message.contextId '{done['contextId']}' to start a new turn.",
    )
    await held(records, done["id"], "mcp:x")
    code, _ = error_of(await rpc(http, "SendMessage", params))
    assert code == -32602
    assert len(docket.added) == added


async def test_a_hung_up_answer_reads_as_finished(
    http, hub, docket, scripted, records, monkeypatch, racy
) -> None:
    """Review Focus 3: a client answered, then hung up before the turn was queued.
    Its task ended cancelled, so the same answer again is -32004 in A2A's words, and
    the conversation takes a new message at once."""
    wire(docket, hub)
    scripted.results = [asking("in_1"), completed("again")]
    first = task_in(await rpc(http, "SendMessage", message()))
    assert first["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
    with monkeypatch.context() as patch:
        reached = hung_up(patch, hub)
        answer = SendRequest(to="assistant", task_id=first["id"], decision="approve")
        send = asyncio.ensure_future(
            hub.send(DEFAULT_TENANT, "default/a2a", answer, wait=0)
        )
        await hang_up(send, reached)
    stored = await records.get(DEFAULT_TENANT, first["id"])
    assert stored is not None and stored.state == TaskState.CANCELLED
    params = message(decision(decision="approve"), taskId=first["id"])
    assert error_of(await rpc(http, "SendMessage", params)) == (
        -32004,
        f"Task '{first['id']}' is cancelled and takes no input. "
        f"Send with message.contextId '{first['contextId']}' to start a new turn.",
    )
    follow = message({"text": "again"}, contextId=first["contextId"])
    task = task_in(await rpc(http, "SendMessage", follow))
    assert task["id"] != first["id"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert scripted.answered == []
    assert scripted.sent == ["hello", "again"]


async def test_context_id_continues_and_an_unknown_context_is_32602(
    http, hub, docket, scripted
) -> None:
    wire(docket, hub)
    scripted.results = [completed("one"), completed("two")]
    first = task_in(await rpc(http, "SendMessage", message()))
    params = message({"text": "again"}, contextId=first["contextId"])
    second = task_in(await rpc(http, "SendMessage", params))
    assert second["contextId"] == first["contextId"]
    assert second["id"] != first["id"]
    assert scripted.sent == ["hello", "again"]

    unknown = message(contextId="ctx_missing")
    assert error_of(await rpc(http, "SendMessage", unknown)) == (
        -32602,
        "Context 'ctx_missing' not found for agent 'assistant'; "
        "omit message.contextId to start a new conversation.",
    )
    assert scripted.sent == ["hello", "again"]


async def test_an_empty_context_or_task_id_is_unset(
    http, hub, docket, scripted
) -> None:
    """Ruling 2: A2A 1.0 is protobuf, where ``""`` is a string's default, so an
    empty ``contextId`` or ``taskId`` starts a new conversation and a new task."""
    wire(docket, hub)
    scripted.results = [completed("one"), completed("two")]
    first = task_in(await rpc(http, "SendMessage", message(contextId="")))
    second = task_in(await rpc(http, "SendMessage", message(contextId="", taskId="")))
    assert first["contextId"] != second["contextId"]
    assert first["id"] != second["id"]
    assert scripted.sent == ["hello", "hello"]


# --- The message's checks ---


@pytest.mark.parametrize(
    ("params", "text"),
    [
        pytest.param(
            {
                "message": {
                    "messageId": "m1",
                    "role": "ROLE_AGENT",
                    "parts": [{"text": "hello"}],
                }
            },
            "message.role must be ROLE_USER.",
            id="agent-role",
        ),
        pytest.param(
            message({"url": "https://files.example.com/a.txt"}), ONLY, id="url"
        ),
        pytest.param(message({"raw": "aGVsbG8="}), ONLY, id="raw"),
        pytest.param(message({"data": {"answer": 42}}), ONLY, id="no-decision"),
        pytest.param(message({"data": "approve"}), ONLY, id="data-not-an-object"),
        pytest.param(
            message({"text": "hi", "data": {"decision": "approve"}}),
            ONLY,
            id="text-and-data",
        ),
        pytest.param(
            message(decision(decision="approve"), decision(decision="reject")),
            ONE_DECISION,
            id="two-decisions",
        ),
        # The hub's own texts (MCP-9), in A2A's words.
        pytest.param(
            {"message": {"messageId": "m1", "role": "ROLE_USER", "parts": []}},
            "SendMessage needs a message, or a decision with message.taskId.",
            id="no-parts",
        ),
        pytest.param(
            message(decision(decision="approve", inputId="call-1")),
            "a decision data part requires message.taskId for an input_required approval task.",
            id="a-decision-without-a-task-id",
        ),
    ],
)
async def test_message_parts_are_checked(
    http, hub, docket, scripted, params: dict, text: str
) -> None:
    wire(docket, hub)
    scripted.results = [completed()]
    assert error_of(await rpc(http, "SendMessage", params)) == (-32602, text)
    assert docket.added == []
    assert await tasks_of(hub) == []


async def test_a_bad_decision_is_32602_with_its_errors(http, hub, docket) -> None:
    params = message(decision(decision="SECRETVAL"), taskId="tsk_1")
    code, text = error_of(await rpc(http, "SendMessage", params))
    assert code == -32602
    assert text.startswith("Invalid params: message.parts.0.data.decision:")
    assert "SECRETVAL" not in text
    assert docket.added == []


async def test_an_offline_agent_is_32602(http, hub, docket, scripted) -> None:
    answer = await rpc(http, "SendMessage", message(), path="/agents/reviewer/a2a")
    assert error_of(answer) == (-32602, "Agent 'reviewer' is currently offline.")
    assert docket.added == []
    assert scripted.sent == []


# --- #35's split ---


async def test_a_store_failure_after_accept_names_the_task(
    http, hub, docket, monkeypatch
) -> None:
    """Review Focus 5: once the hub accepted the send, the error names the task to
    poll, never "try again", which would start a second one."""

    async def wait(self: TaskRecords, *args: Any, **kwargs: Any) -> None:
        raise StoreUnavailable("redis://user:pw@host.example.com")

    monkeypatch.setattr(TaskRecords, "wait", wait)
    answer = await rpc(http, "SendMessage", message())
    [task_id] = await tasks_of(hub)
    assert error_of(answer) == (
        -32603,
        f"Hotline's store can't be reached; poll GetTask with id '{task_id}'.",
    )
    assert "user:pw" not in answer.text


async def test_a_store_failure_before_accept_says_try_again(
    http, hub, docket, monkeypatch
) -> None:
    async def claim_context(self: TaskRecords, *args: Any, **kwargs: Any) -> bool:
        raise StoreConflict("hotline:context:secretkey")

    monkeypatch.setattr(TaskRecords, "claim_context", claim_context)
    answer = await rpc(http, "SendMessage", message())
    assert error_of(answer) == (-32603, errors.STORE_BUSY)
    assert await tasks_of(hub) == []
    assert docket.added == []
