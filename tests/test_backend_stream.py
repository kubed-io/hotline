"""Consuming a Responses SSE stream."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import anyio
import httpx2
import pytest

from kubed.hotline.backends import openai_responses
from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend
from kubed.hotline.domain import TaskState
from tests.mock_backends import FakeTask, OpenAIMock, client_for, openai_agent, text

pytestmark = pytest.mark.unit


async def test_a_stream_reports_progress_and_maps_the_completed_response() -> None:
    mock, agent = OpenAIMock(), openai_agent(model="gpt-5", stream=True)
    seen: list[str] = []

    async def progress(so_far: str) -> None:
        seen.append(so_far)

    async with client_for(mock.app, streaming=True) as client:
        backend = OpenAIResponsesBackend(client)
        result = await backend.send(agent, FakeTask(), "hello", progress=progress)
    (sent,) = mock.requests
    assert sent.json["stream"] is True
    assert sent.headers["accept"] == "text/event-stream"
    assert seen == ["Hel", "Hello"]
    assert result.state is TaskState.COMPLETED
    assert text(result) == "Hello"
    assert result.cursor == "resp_1"


async def test_a_stream_is_read_without_a_progress_callback() -> None:
    agent = openai_agent(model="gpt-5", stream=True)
    async with client_for(OpenAIMock().app, streaming=True) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hello")
    assert text(result) == "Hello"


async def test_a_stream_that_ends_early_fails() -> None:
    agent = openai_agent(model="gpt-5", stream=True)
    async with client_for(OpenAIMock().app, streaming=True) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "cut")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent's stream ended before the response finished",
    )


async def test_queued_in_progress_unknown_events_and_keepalives_are_skipped() -> None:
    agent = openai_agent(model="gpt-5", stream=True)
    async with client_for(OpenAIMock().app, streaming=True) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "noisy")
    assert result.state is TaskState.COMPLETED
    assert text(result) == "Hello"
    # created, queued, in_progress, the unknown event, two deltas, the item, completed
    assert result.backend_state["sequence_number"] == 7


async def test_a_bare_error_event_fails_the_turn_and_keeps_the_sequence() -> None:
    agent = openai_agent(model="gpt-5", stream=True)
    async with client_for(OpenAIMock().app, streaming=True) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "error")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "server_error: the model is down",
    )
    assert result.backend_state["sequence_number"] == 1


async def test_a_failed_event_fails_the_turn() -> None:
    agent = openai_agent(model="gpt-5", stream=True)
    async with client_for(OpenAIMock().app, streaming=True) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "fail")
    assert (result.state, result.status_message) == (TaskState.FAILED, "boom")


def _sse_app(*events: dict[str, Any]) -> Any:
    """An ASGI app that answers any request with exactly ``events`` as SSE."""

    async def app(scope: Any, receive: Any, send: Any) -> None:
        head = {"type": "http.response.start", "status": 200}
        await send({**head, "headers": [(b"content-type", b"text/event-stream")]})
        for event in events:
            data = f"data: {json.dumps(event)}\n\n".encode()
            await send({"type": "http.response.body", "body": data, "more_body": True})
        await send({"type": "http.response.body", "body": b""})

    return app


@pytest.mark.parametrize("response", ["abc", ["x"]])
async def test_a_final_event_whose_response_is_not_an_object_fails(
    response: Any,
) -> None:
    agent = openai_agent(model="gpt-5", stream=True)
    app = _sse_app({"type": "response.completed", "response": response})
    async with client_for(app, streaming=True) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent's response has no known status",
    )


FINISHED = {
    "type": "response.completed",
    "response": {
        "id": "resp_1",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": "Hi"}],
            }
        ],
    },
}


async def test_an_event_whose_type_is_not_text_is_skipped() -> None:
    agent = openai_agent(model="gpt-5", stream=True, timeout=2)
    app = _sse_app(
        {"type": ["response.completed"]},
        {"type": {"x": 1}},
        {"type": 5, "sequence_number": 4},
        FINISHED,
    )
    async with client_for(app, streaming=True) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert result.state is TaskState.COMPLETED
    assert text(result) == "Hi"
    assert result.backend_state["sequence_number"] == 4


async def test_a_delta_that_is_not_text_is_ignored() -> None:
    agent = openai_agent(model="gpt-5", stream=True, timeout=2)
    delta = "response.output_text.delta"
    app = _sse_app(
        {"type": delta, "delta": 5},
        {"type": delta, "delta": None},
        {"type": delta, "delta": ["x"]},
        {"type": delta, "delta": "Hi"},
        {"type": delta, "delta": {"t": "x"}},
        FINISHED,
    )
    seen: list[str] = []

    async def progress(so_far: str) -> None:
        seen.append(so_far)

    async with client_for(app, streaming=True) as client:
        backend = OpenAIResponsesBackend(client)
        result = await backend.send(agent, FakeTask(), "hi", progress=progress)
    assert seen == ["Hi"]
    assert result.state is TaskState.COMPLETED
    assert text(result) == "Hi"


async def test_a_streamed_response_left_unfinished_fails_the_turn() -> None:
    """Nothing follows a streamed response, so one still running fails (F3)."""
    agent = openai_agent(model="gpt-5", stream=True, timeout=0.5)
    for status in ("queued", "in_progress"):
        unfinished = {"id": "resp_1", "status": status, "output": []}
        app = _sse_app({"type": "response.completed", "response": unfinished})
        async with client_for(app, streaming=True) as client:
            result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
        assert (result.state, result.status_message) == (
            TaskState.FAILED,
            "the agent's response is unfinished and has no id to follow",
        )
        assert result.backend_state["response_id"] == "resp_1"


async def test_an_error_event_with_a_non_text_message_fails_with_the_default() -> None:
    agent = openai_agent(model="gpt-5", stream=True)
    app = _sse_app({"type": "error", "code": 5, "message": {"x": 1}})
    async with client_for(app, streaming=True) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent's stream reported an error",
    )


BACKGROUND = {"background": True}


async def test_a_background_stream_that_ends_early_cancels_and_keeps_its_place() -> (
    None
):
    """BCK-5, BCK-16: the stream ended, the response may still run."""
    mock = OpenAIMock()
    agent = openai_agent(model="gpt-5", stream=True, body=BACKGROUND)
    async with client_for(mock.app, streaming=True) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "cut")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent's stream ended before the response finished",
    )
    assert mock.cancelled == ["resp_1"]
    assert result.backend_state["response_id"] == "resp_1"
    assert result.backend_state["sequence_number"] == 1


def _sse(event: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(event)}\n\n".encode()


def _cut_stream(calls: list[tuple[str, str]], hang: bool) -> httpx2.MockTransport:
    """A stream that starts ``resp_1``, sends one delta, then hangs or is reset. A
    cancel is answered."""

    async def body() -> AsyncIterator[bytes]:
        started = {"id": "resp_1", "status": "in_progress", "output": []}
        yield _sse(
            {"type": "response.created", "sequence_number": 0, "response": started}
        )
        delta = {"type": "response.output_text.delta", "delta": "Hel"}
        yield _sse({**delta, "sequence_number": 1})
        if hang:
            await anyio.sleep_forever()
        raise httpx2.ReadError("connection reset")

    def handle(request: httpx2.Request) -> httpx2.Response:
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/cancel"):
            return httpx2.Response(200, content=b"{}")
        sse = {"content-type": "text/event-stream"}
        return httpx2.Response(200, headers=sse, content=body())

    return httpx2.MockTransport(handle)


@pytest.mark.parametrize(
    ("hang", "message"),
    [
        (False, "lost the connection to the agent: connection reset"),
        (True, "the agent did not answer within 0.3 s"),
    ],
    ids=["read-error", "timeout"],
)
async def test_a_cut_background_stream_cancels_and_keeps_its_place(
    monkeypatch, hang: bool, message: str
) -> None:
    """BCK-5, BCK-16: the last sequence and the streamed id survive, the cursor is
    the task's own, and the response is cancelled once."""
    monkeypatch.setattr(openai_responses, "CANCEL_TIMEOUT", 0.5)
    calls: list[tuple[str, str]] = []
    agent = openai_agent(model="gpt-5", stream=True, body=BACKGROUND, timeout=0.3)
    task = FakeTask(backend_state={"cursor": "resp_0", "response_id": "resp_0"})
    transport = _cut_stream(calls, hang)
    async with httpx2.AsyncClient(transport=transport) as client:
        result = await OpenAIResponsesBackend(client).send(agent, task, "hi")
    assert (result.state, result.status_message) == (TaskState.FAILED, message)
    assert result.backend_state["response_id"] == "resp_1"
    assert result.backend_state["sequence_number"] == 1
    assert result.cursor == "resp_0"
    assert result.backend_state["cursor"] == "resp_0"
    assert calls == [
        ("POST", "/v1/responses"),
        ("POST", "/v1/responses/resp_1/cancel"),
    ]


@pytest.mark.parametrize(
    ("given", "message", "cancelled"),
    [
        ("fail", "boom", []),
        ("error", "server_error: the model is down", ["resp_1"]),
    ],
    ids=["failed-event", "error-event"],
)
async def test_a_failed_background_stream_cancels_only_what_still_runs(
    given: str, message: str, cancelled: list[str]
) -> None:
    """BCK-16: ``response.failed`` says the response runs no more; a bare ``error``
    event says nothing of it, so it is cancelled, once."""
    mock = OpenAIMock()
    agent = openai_agent(model="gpt-5", stream=True, body=BACKGROUND)
    async with client_for(mock.app, streaming=True) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), given)
    assert (result.state, result.status_message) == (TaskState.FAILED, message)
    assert mock.cancelled == cancelled


async def test_a_stream_whose_start_says_it_finished_is_not_cancelled() -> None:
    """BCK-16: a start event's own terminal status counts, as a final event's does."""
    calls: list[tuple[str, str]] = []
    stopped = {"id": "resp_1", "status": "cancelled", "output": []}
    events = _sse_app({"type": "response.in_progress", "response": stopped})

    async def app(scope: Any, receive: Any, send: Any) -> None:
        calls.append((scope["method"], scope["path"]))
        await events(scope, receive, send)

    agent = openai_agent(model="gpt-5", stream=True, body=BACKGROUND, timeout=0.5)
    async with client_for(app, streaming=True) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent's stream ended before the response finished",
    )
    assert calls == [("POST", "/v1/responses")]


@pytest.mark.parametrize("kind", ["response.completed", "response.failed"])
async def test_a_final_event_finishes_the_response_whatever_its_status(
    kind: str,
) -> None:
    """BCK-16: a final event says the response is done, even when its body has no
    ``status``: the turn fails, and nothing is cancelled."""
    calls: list[tuple[str, str]] = []
    created = {"id": "resp_1", "status": "in_progress", "output": []}
    events = _sse_app(
        {"type": "response.created", "response": created},
        {"type": kind, "response": {"id": "resp_1"}},
    )

    async def app(scope: Any, receive: Any, send: Any) -> None:
        calls.append((scope["method"], scope["path"]))
        await events(scope, receive, send)

    agent = openai_agent(model="gpt-5", stream=True, body=BACKGROUND, timeout=0.5)
    async with client_for(app, streaming=True) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent's response has no known status",
    )
    assert calls == [("POST", "/v1/responses")]
