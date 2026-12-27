"""A2A 1.0's streams: SendStreamingMessage (A2A-10) and SubscribeToTask (A2A-11),
read from the task's record, through a transport that hands over each SSE event as
the app sends it."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from kubed.mcp import QuickMCP
from kubed.mcp.bus import Bus
from kubed.mcp.store import StoreUnavailable

from kubed.hotline.a2a import errors, service
from kubed.hotline.backends import Progress, TurnResult
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    Artifact,
    SendRequest,
    TaskNotFound,
    TaskQuery,
    TaskState,
    TextPart,
)
from kubed.hotline.hub import Hub, TaskRecords
from kubed.hotline.main import create_app
from tests.a2a_client import VERSION, rpc
from tests.conftest import AGENTS, BACKENDS
from tests.fakes import Scripted, closed, completed, pending, until, wire
from tests.streaming_asgi import StreamingASGITransport

pytestmark = pytest.mark.unit

PATH = "/agents/assistant/a2a"
THINKING = "thinking it over"
# Every bounded wait in this module: none of them is an assertion on timing.
ENDS = 5.0


@pytest.fixture
def app(engine) -> QuickMCP:
    return create_app({**engine, "backends": BACKENDS, "agents": AGENTS})


def client_of(app: QuickMCP) -> httpx2.AsyncClient:
    """A client of ``app`` that reads each event as it is sent: enter it inside the
    test, never in a fixture."""
    transport = StreamingASGITransport(app.server.http_app())
    return httpx2.AsyncClient(transport=transport, base_url="http://test")


def body(method: str, params: dict[str, Any], id: int | str = 7) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id, "method": method, "params": params}


def message(text: str = "hello", **fields: Any) -> dict[str, Any]:
    return {
        "message": {
            "messageId": "m1",
            "role": "ROLE_USER",
            "parts": [{"text": text}],
            **fields,
        }
    }


@asynccontextmanager
async def opened(
    client: httpx2.AsyncClient,
    method: str,
    params: dict[str, Any],
    id: int = 7,
    *,
    headers: dict[str, str] | None = None,
) -> AsyncIterator[tuple[httpx2.Response, AsyncIterator[str]]]:
    """A stream, and its lines as they arrive, blank ones skipped. ``headers`` go
    with ``A2A-Version``."""
    async with client.stream(
        "POST",
        PATH,
        json=body(method, params, id),
        headers={**VERSION, **(headers or {})},
    ) as response:

        async def lines() -> AsyncIterator[str]:
            async for line in response.aiter_lines():
                if line:
                    yield line

        yield response, lines()


def events(source: httpx2.Response | list[str]) -> list[dict[str, Any]]:
    """Each ``data:`` line as JSON; a comment (``: keep-alive``) is skipped."""
    lines = source.text.splitlines() if isinstance(source, httpx2.Response) else source
    return [
        json.loads(line[len("data:") :]) for line in lines if line.startswith("data:")
    ]


def kind_of(event: dict[str, Any]) -> str:
    """The one field a StreamResponse sets."""
    [kind] = event["result"]
    return kind


def state_in(event: dict[str, Any]) -> str:
    result = event["result"]
    return (result.get("task") or result.get("statusUpdate"))["status"]["state"]


def with_artifact(text: str = "done") -> TurnResult:
    return completed(
        text,
        artifacts=[
            Artifact(artifact_id="art-1", name="report", parts=[TextPart(text="r")])
        ],
    )


def reporting(scripted: Scripted, ready: asyncio.Event) -> None:
    """``scripted`` waits on ``ready``, reports a partial message, then waits on its
    gate: a working status update the stream's first frame can't already hold."""

    async def send(
        agent: Any, task: Any, text: str, *, progress: Progress | None = None
    ) -> TurnResult:
        scripted.sent.append(text)
        assert progress is not None
        await ready.wait()
        await progress(THINKING)
        return await scripted._next()

    scripted.send = send  # type: ignore[method-assign]


def asking(*ids: str) -> TurnResult:
    return TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending(*ids))


async def only_task(hub: Hub) -> str:
    page = await hub.list_tasks(
        DEFAULT_TENANT, "default/a2a", TaskQuery(agent="assistant")
    )
    [record] = page.tasks
    return record.task_id


async def state_of(hub: Hub, task_id: str, caller: str = "default/a2a") -> TaskState:
    return (await hub.get(DEFAULT_TENANT, caller, task_id)).state


# --- SendStreamingMessage ---


async def test_a_stream_is_the_task_then_updates(app, hub, docket, scripted) -> None:
    wire(docket, hub)
    ready = asyncio.Event()
    reporting(scripted, ready)
    scripted.gate = asyncio.Event()
    scripted.results = [with_artifact()]
    seen: list[str] = []
    async with asyncio.timeout(ENDS), client_of(app) as client:
        async with opened(client, "SendStreamingMessage", message()) as (answer, lines):
            assert answer.status_code == 200
            assert answer.headers["content-type"].startswith("text/event-stream")
            assert answer.headers["cache-control"] == "no-cache"
            # A proxy (NGINX) would otherwise hold the events back.
            assert answer.headers["x-accel-buffering"] == "no"
            async for line in lines:
                seen.append(line)
                # The task is out: let the backend report its partial message, and
                # once that status update is out too, let it finish.
                ready.set()
                if "statusUpdate" in line and THINKING in line:
                    scripted.gate.set()
        await asyncio.gather(*docket.tasks.values())

    got = events(seen)
    assert {e["id"] for e in got} == {7}
    assert all(set(e) == {"jsonrpc", "id", "result"} for e in got)
    kinds = [kind_of(e) for e in got]
    assert kinds[0] == "task"
    assert state_in(got[0]) in ("TASK_STATE_SUBMITTED", "TASK_STATE_WORKING")
    task_id = got[0]["result"]["task"]["id"]
    working = [
        e["result"]["statusUpdate"]["status"]
        for e in got[1:]
        if kind_of(e) == "statusUpdate" and state_in(e) == "TASK_STATE_WORKING"
    ]
    assert working, kinds
    assert working[-1]["message"]["parts"] == [{"text": THINKING}]
    [artifact] = [e for e in got if kind_of(e) == "artifactUpdate"]
    update = artifact["result"]["artifactUpdate"]
    assert update["taskId"] == task_id
    assert update["artifact"]["artifactId"] == "art-1"
    assert update["lastChunk"] is True
    assert kinds.index("artifactUpdate") > kinds.index("statusUpdate")
    assert kinds[-1] == "statusUpdate"
    assert state_in(got[-1]) == "TASK_STATE_COMPLETED"
    assert got[-1]["result"]["statusUpdate"]["taskId"] == task_id
    assert scripted.sent == ["hello"]


async def test_a_stream_honours_history_length(app, hub, docket, scripted) -> None:
    wire(docket, hub)
    scripted.results = [asking("call-1"), completed("ok"), completed("ok")]
    async with asyncio.timeout(ENDS), client_of(app) as client:
        first = await rpc(client, "SendMessage", message())
        task_id = first.json()["result"]["task"]["id"]
        answer = {
            "message": {
                "messageId": "m2",
                "role": "ROLE_USER",
                "taskId": task_id,
                "parts": [
                    {
                        "data": {"inputs": {"call-1": True}},
                        "mediaType": "application/json",
                    }
                ],
            }
        }

        # Held, so the first frame is the task as the answer queued it.
        scripted.gate = asyncio.Event()
        async with opened(
            client,
            "SendStreamingMessage",
            {**answer, "configuration": {"historyLength": 1}},
        ) as (_, lines):
            [head] = events([await anext(lines)])
            scripted.gate.set()
            async for _line in lines:
                pass
        assert [m["role"] for m in head["result"]["task"]["history"]] == ["ROLE_USER"]
        await asyncio.gather(*docket.tasks.values())

        # A fresh input-required task, for the 0.
        scripted.results = [asking("call-2"), completed("ok")]
        again = await rpc(client, "SendMessage", message())
        task_id = again.json()["result"]["task"]["id"]
        answer["message"]["taskId"] = task_id
        answer["message"]["parts"][0]["data"] = {"inputs": {"call-2": True}}
        none = await rpc(
            client,
            "SendStreamingMessage",
            {**answer, "configuration": {"historyLength": 0}},
        )
        [head, *_] = events(none)
        assert "history" not in head["result"]["task"]
        await asyncio.gather(*docket.tasks.values())

        added = len(docket.added)
        refused = await rpc(
            client,
            "SendStreamingMessage",
            {**message(), "configuration": {"historyLength": -1}},
        )
    assert refused.headers["content-type"].startswith("application/json")
    assert refused.json()["error"] == {
        "code": -32602,
        "message": "historyLength must be 0 or more.",
    }
    assert len(docket.added) == added


async def test_a_stream_closes_on_input_required(app, hub, docket, scripted) -> None:
    """Review Focus 4: an approval ends the stream; the client answers it with a new
    message."""
    wire(docket, hub)
    scripted.results = [asking("call-1")]
    async with asyncio.timeout(ENDS), client_of(app) as client:
        answer = await rpc(client, "SendStreamingMessage", message())
        await asyncio.gather(*docket.tasks.values())
    assert answer.headers["content-type"].startswith("text/event-stream")
    got = events(answer)
    assert state_in(got[-1]) == "TASK_STATE_INPUT_REQUIRED"
    last = got[-1]["result"].get("statusUpdate") or got[-1]["result"]["task"]
    data = [p["data"] for p in last["status"]["message"]["parts"] if "data" in p]
    assert [d["inputId"] for d in data] == ["call-1"]
    assert [state_in(e) for e in got].count("TASK_STATE_INPUT_REQUIRED") == 1


async def test_a_disconnect_leaves_the_task_running(
    app, hub, docket, scripted, caplog
) -> None:
    """Review Focus 4: hanging up ends only the stream. The task runs on, nothing
    is cancelled, and nothing is logged as an error."""
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed("late")]
    with caplog.at_level(logging.DEBUG):
        async with asyncio.timeout(ENDS), client_of(app) as client:
            async with opened(client, "SendStreamingMessage", message()) as (_, lines):
                first = await anext(lines)
            [event] = events([first])
            task_id = event["result"]["task"]["id"]

            # The backend has the turn: the task was claimed, so it is working.
            await until(lambda: scripted.sent, timeout=ENDS)
            assert await state_of(hub, task_id) == TaskState.WORKING
            scripted.gate.set()
            await asyncio.gather(*docket.tasks.values())

    assert await state_of(hub, task_id) == TaskState.COMPLETED
    assert scripted.cancelled == []
    assert docket.cancelled == []
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []


async def test_a_stream_cut_before_the_end_is_mailed(
    app, hub, docket, scripted
) -> None:
    """MAIL-34: a named stream its client closed after the first frame was given the
    task running, so the end is mailed, once. A stream read to its end gave the end,
    so nothing is."""
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed("late"), completed("read")]
    alice = {"Hotline-Agent": "alice"}
    records = await app.resolve(TaskRecords)

    async def mailed() -> list[tuple[str, TaskState]]:
        found = await records.outcomes(DEFAULT_TENANT, "default/alice@.a2a")
        return [(r.task_id, r.state) for r in found]

    async with asyncio.timeout(ENDS), client_of(app) as client:
        async with opened(client, "SendStreamingMessage", message(), headers=alice) as (
            _,
            lines,
        ):
            first = await anext(lines)
        [event] = events([first])
        task_id = event["result"]["task"]["id"]
        await until(lambda: scripted.sent, timeout=ENDS)
        scripted.gate.set()
        await asyncio.gather(*docket.tasks.values())
        await until(mailed, timeout=ENDS)
        cut = await mailed()

        async with opened(client, "SendStreamingMessage", message(), headers=alice) as (
            _,
            lines,
        ):
            seen = [line async for line in lines]
        await asyncio.gather(*docket.tasks.values())
        after = await mailed()
    assert cut == [(task_id, TaskState.COMPLETED)]
    assert state_in(events(seen)[-1]) == "TASK_STATE_COMPLETED"
    assert after == [(task_id, TaskState.COMPLETED)]


async def test_a_streaming_refusal_is_plain_json(app, hub, docket, scripted) -> None:
    async with asyncio.timeout(ENDS), client_of(app) as client:
        answer = await rpc(
            client, "SendStreamingMessage", message(contextId="ctx_missing")
        )
    assert answer.headers["content-type"].startswith("application/json")
    assert answer.json() == {
        "jsonrpc": "2.0",
        "id": 1,
        "error": {
            "code": -32602,
            "message": "Context 'ctx_missing' not found for agent 'assistant'; "
            "omit message.contextId to start a new conversation.",
        },
    }
    assert docket.added == []
    assert scripted.sent == []


async def test_keep_alive(app, hub, docket, scripted, monkeypatch) -> None:
    monkeypatch.setattr(service, "KEEPALIVE", 0.05, raising=False)
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed()]
    seen: list[str] = []
    async with asyncio.timeout(ENDS), client_of(app) as client:
        async with opened(client, "SendStreamingMessage", message()) as (_, lines):
            async for line in lines:
                seen.append(line)
                if line == ": keep-alive":
                    scripted.gate.set()
        await asyncio.gather(*docket.tasks.values())

    assert ": keep-alive" in seen
    last = max(i for i, line in enumerate(seen) if line.startswith("data:"))
    assert seen.index(": keep-alive") < last
    assert state_in(events(seen)[-1]) == "TASK_STATE_COMPLETED"
    monkeypatch.undo()
    assert service.KEEPALIVE == 15.0


def stopped(answer: httpx2.Response, task_id: str, id: int = 1) -> None:
    """``answer`` is the task, then the error naming it to poll, with no keep-alive
    between: the stream never spun."""
    got = events(answer)
    assert len(got) == 2, got
    assert kind_of(got[0]) == "task"
    assert got[0]["result"]["task"]["id"] == task_id
    assert got[1] == {
        "jsonrpc": "2.0",
        "id": id,
        "error": {
            "code": -32603,
            "message": errors.POLL_STOPPED.format(task_id=task_id),
        },
    }
    assert ": keep-alive" not in answer.text


def warned_once(caplog: pytest.LogCaptureFixture, task_id: str) -> None:
    warned = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warned) == 1, [r.getMessage() for r in warned]
    assert task_id in warned[0].getMessage()


async def test_a_closed_bus_ends_the_stream(
    app, hub, docket, scripted, monkeypatch, caplog
) -> None:
    """The bus closed (the server stopping): the stream ends with an error naming the
    task to poll, never spinning on keep-alives. ``docket`` isn't wired, so the task
    stays submitted."""
    monkeypatch.setattr(Bus, "wait_for", closed)
    with caplog.at_level(logging.WARNING):
        async with asyncio.timeout(ENDS), client_of(app) as client:
            answer = await rpc(client, "SendStreamingMessage", message())
            task_id = await only_task(hub)
    stopped(answer, task_id)
    warned_once(caplog, task_id)


async def test_a_closed_bus_ends_a_subscription(
    app, hub, docket, scripted, monkeypatch, caplog
) -> None:
    sent = await hub.send(
        DEFAULT_TENANT, "default/a2a", SendRequest(to="assistant", message="hi"), wait=0
    )
    assert sent.state == TaskState.SUBMITTED
    monkeypatch.setattr(Bus, "wait_for", closed)
    with caplog.at_level(logging.WARNING):
        async with asyncio.timeout(ENDS), client_of(app) as client:
            answer = await rpc(client, "SubscribeToTask", {"id": sent.task_id})
    stopped(answer, sent.task_id)
    warned_once(caplog, sent.task_id)


async def test_a_slow_stream_is_never_taken_for_a_closed_bus(
    app, hub, docket, scripted, monkeypatch
) -> None:
    """Review Focus 5: a live wait runs its whole timeout, so a slow agent's stream
    gets keep-alives and ends with its message, never with the closed-bus error. The
    one assertion on timing in this module."""
    monkeypatch.setattr(service, "KEEPALIVE", 0.05, raising=False)
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed()]
    seen: list[str] = []
    async with asyncio.timeout(ENDS), client_of(app) as client:
        async with opened(client, "SendStreamingMessage", message()) as (_, lines):
            async for line in lines:
                seen.append(line)
                if seen.count(": keep-alive") == 3:
                    scripted.gate.set()
        await asyncio.gather(*docket.tasks.values())

    assert seen.count(": keep-alive") >= 3
    got = events(seen)
    assert all("error" not in e for e in got), got
    assert kind_of(got[-1]) == "statusUpdate"
    assert state_in(got[-1]) == "TASK_STATE_COMPLETED"


# --- SubscribeToTask ---


async def test_subscribe_starts_from_the_current_state(
    app, hub, docket, scripted
) -> None:
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [with_artifact()]
    sent = await hub.send(
        DEFAULT_TENANT, "default/a2a", SendRequest(to="assistant", message="hi"), wait=0
    )
    await until(lambda: scripted.sent, timeout=ENDS)
    stored = await hub.get(DEFAULT_TENANT, "default/a2a", sent.task_id)
    assert stored.state == TaskState.WORKING

    seen: list[str] = []
    async with asyncio.timeout(ENDS), client_of(app) as client:
        params = {"id": stored.task_id}
        async with opened(client, "SubscribeToTask", params, id=9) as (answer, lines):
            assert answer.headers["content-type"].startswith("text/event-stream")
            async for line in lines:
                seen.append(line)
                scripted.gate.set()
        await asyncio.gather(*docket.tasks.values())

    got = events(seen)
    assert {e["id"] for e in got} == {9}
    assert kind_of(got[0]) == "task"
    task = got[0]["result"]["task"]
    assert (task["id"], task["status"]["state"]) == (
        stored.task_id,
        "TASK_STATE_WORKING",
    )
    assert task["status"]["timestamp"] == stored.updated_at
    assert "artifactUpdate" in [kind_of(e) for e in got]
    assert state_in(got[-1]) == "TASK_STATE_COMPLETED"


async def test_subscribe_to_a_terminal_task_is_32004(
    app, hub, docket, scripted
) -> None:
    wire(docket, hub)
    scripted.results = [completed()]
    sent = await hub.send(
        DEFAULT_TENANT, "default/a2a", SendRequest(to="assistant", message="hi"), wait=5
    )
    assert sent.state == TaskState.COMPLETED
    async with asyncio.timeout(ENDS), client_of(app) as client:
        answer = await rpc(client, "SubscribeToTask", {"id": sent.task_id})
    assert answer.headers["content-type"].startswith("application/json")
    assert answer.json()["error"] == {
        "code": -32004,
        "message": f"Task '{sent.task_id}' is completed; read it with GetTask.",
    }


async def test_subscribe_to_another_callers_task_is_not_found(
    app, hub, docket, scripted
) -> None:
    """Review Focus 3: another caller's task, or one on another agent's endpoint,
    is missing, and nothing is streamed. No turn runs: ``docket`` isn't wired."""
    theirs = await hub.send(
        DEFAULT_TENANT,
        "default/alice",
        SendRequest(to="assistant", message="hi"),
        wait=0,
    )
    async with asyncio.timeout(ENDS), client_of(app) as client:
        answer = await rpc(client, "SubscribeToTask", {"id": theirs.task_id})
        elsewhere = await rpc(
            client,
            "SubscribeToTask",
            {"id": theirs.task_id},
            path="/agents/reviewer/a2a",
            headers={"Hotline-Agent": "alice"},
        )
    for refused in (answer, elsewhere):
        assert refused.headers["content-type"].startswith("application/json")
        assert refused.json()["error"] == {
            "code": -32001,
            "message": f"Task '{theirs.task_id}' not found.",
        }
    assert docket.cancelled == []
    assert await state_of(hub, theirs.task_id, "default/alice") == TaskState.SUBMITTED


async def test_a_task_gone_mid_stream_ends_with_an_error_event(
    app, hub, docket, scripted, monkeypatch
) -> None:
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed()]

    async def wait(
        self: Hub, tenant: str, caller: str, task_id: str, **kwargs: Any
    ) -> Any:
        raise TaskNotFound(f"Task '{task_id}' not found.")

    monkeypatch.setattr(Hub, "wait", wait)
    async with asyncio.timeout(ENDS), client_of(app) as client:
        answer = await rpc(client, "SendStreamingMessage", message())
        task_id = await only_task(hub)
        scripted.gate.set()
        await asyncio.gather(*docket.tasks.values())

    assert answer.headers["content-type"].startswith("text/event-stream")
    got = events(answer)
    assert kind_of(got[0]) == "task"
    assert got[-1] == {
        "jsonrpc": "2.0",
        "id": 1,
        "error": {"code": -32001, "message": f"Task '{task_id}' not found."},
    }


async def test_a_store_failure_mid_stream_names_the_task(
    app, hub, docket, scripted, monkeypatch, caplog
) -> None:
    """#35's split: once the hub accepted the send, the last event names the task to
    poll with GetTask, never "try again", and quotes nothing the store said."""
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed()]

    async def wait(
        self: Hub, tenant: str, caller: str, task_id: str, **kwargs: Any
    ) -> Any:
        raise StoreUnavailable("redis://user:pw@host.example.com")

    monkeypatch.setattr(Hub, "wait", wait)
    with caplog.at_level(logging.DEBUG):
        async with asyncio.timeout(ENDS), client_of(app) as client:
            answer = await rpc(client, "SendStreamingMessage", message())
            task_id = await only_task(hub)
            scripted.gate.set()
            await asyncio.gather(*docket.tasks.values())

    got = events(answer)
    assert kind_of(got[0]) == "task"
    assert got[-1]["error"] == {
        "code": -32603,
        "message": errors.POLL_DOWN.format(task_id=task_id),
    }
    assert "user:pw" not in answer.text
    assert "user:pw" not in caplog.text


# --- The tenant (TNT-6) ---


async def test_a_stream_and_a_subscribe_run_in_the_requests_tenant(
    app, hub, docket, scripted
) -> None:
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [with_artifact()]
    seen: list[str] = []
    async with asyncio.timeout(ENDS), client_of(app) as client:
        params = {**message(), "tenant": "work"}
        async with opened(client, "SendStreamingMessage", params) as (_, lines):
            async for line in lines:
                seen.append(line)
                scripted.gate.set()
        await asyncio.gather(*docket.tasks.values())
        got = events(seen)
        task_id = got[0]["result"]["task"]["id"]
        assert state_in(got[-1]) == "TASK_STATE_COMPLETED"
        assert (await hub.get("work", "default/a2a", task_id)).tenant == "work"
        with pytest.raises(TaskNotFound):
            await hub.get(DEFAULT_TENANT, "default/a2a", task_id)
        # The subscribe finds it in work only: here it is settled, so -32004; in
        # default it is not there at all.
        for tenant, code in (("work", -32004), ("personal", -32001)):
            answer = await rpc(
                client, "SubscribeToTask", {"id": task_id, "tenant": tenant}
            )
            assert answer.json()["error"]["code"] == code
