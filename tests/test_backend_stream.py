"""Consuming a Responses SSE stream."""

from __future__ import annotations

import json
from typing import Any

import pytest
from mock_backends import FakeTask, OpenAIMock, client_for, openai_agent, text

from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend
from kubed.hotline.domain import TaskState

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
