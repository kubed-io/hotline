"""Cancelling a turn, and the best-effort cancel of a background response."""

from __future__ import annotations

import json
from functools import partial
from typing import Any

import anyio
import httpx2
import pytest

from kubed.hotline.backends import openai_responses
from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend
from kubed.hotline.domain import TaskState
from tests.mock_backends import (
    FakeTask,
    N8nMock,
    OpenAIMock,
    client_for,
    n8n_agent,
    openai_agent,
    text,
)

pytestmark = pytest.mark.unit

BACKGROUND = {"background": True}


async def test_cancelling_a_turn_closes_the_request_and_posts_nothing() -> None:
    mock, agent = OpenAIMock(), openai_agent(model="gpt-5")
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        async with anyio.create_task_group() as group:
            group.start_soon(backend.send, agent, FakeTask(), "hang")
            await mock.arrived.wait()
            group.cancel_scope.cancel()
    assert mock.closed
    assert mock.cancelled == []


async def test_cancelling_a_background_stream_cancels_the_response() -> None:
    mock, ready = OpenAIMock(), anyio.Event()
    agent = openai_agent(model="gpt-5", stream=True, body=BACKGROUND)

    async def progress(so_far: str) -> None:
        ready.set()  # the delta comes after response.created, so the id is known

    async with client_for(mock.app, streaming=True) as client:
        backend = OpenAIResponsesBackend(client)
        send = partial(backend.send, agent, FakeTask(), "hang", progress=progress)
        async with anyio.create_task_group() as group:
            group.start_soon(send)
            await ready.wait()
            group.cancel_scope.cancel()
    assert mock.closed
    assert mock.cancelled == ["resp_1"]
    assert mock.requests[-1].headers["authorization"] == "Bearer sk-test"


@pytest.mark.parametrize("response_id", ["resp_gone", "resp_405"])
async def test_cancel_ignores_404_and_405(response_id: str) -> None:
    mock, agent = OpenAIMock(), openai_agent(model="gpt-5", body=BACKGROUND)
    task = FakeTask(backend_state={"response_id": response_id})
    async with client_for(mock.app) as client:
        await OpenAIResponsesBackend(client).cancel(agent, task)
    assert mock.cancelled == [response_id]
    assert mock.requests[-1].path == f"/v1/responses/{response_id}/cancel"


async def test_cancel_gives_up_after_its_cap(monkeypatch) -> None:
    monkeypatch.setattr(openai_responses, "CANCEL_TIMEOUT", 0.05)
    agent = openai_agent(model="gpt-5", body=BACKGROUND)
    task = FakeTask(backend_state={"response_id": "resp_slow"})
    async with client_for(OpenAIMock().app) as client:
        with anyio.fail_after(1):
            await OpenAIResponsesBackend(client).cancel(agent, task)


async def test_a_second_cancel_is_harmless() -> None:
    mock, agent = OpenAIMock(), openai_agent(model="gpt-5", body=BACKGROUND)
    task = FakeTask(backend_state={"response_id": "resp_1"})
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        await backend.cancel(agent, task)
        await backend.cancel(agent, task)
    assert mock.cancelled == ["resp_1", "resp_1"]


async def test_an_n8n_entry_never_posts_a_cancel() -> None:
    """BCK-29: n8n's webhook channel has no cancel, and its ids can't be fetched."""
    mock, agent = N8nMock(), n8n_agent()
    task = FakeTask(backend_state={"response_id": "resp_9", "cursor": "conv_1"})
    async with client_for(mock.app) as client:
        await OpenAIResponsesBackend(client).cancel(agent, task)
    assert mock.requests == []


@pytest.mark.parametrize(
    ("body", "state"),
    [({}, {"response_id": "resp_1"}), (BACKGROUND, {"cursor": "resp_0"})],
    ids=["no-background", "no-response-id"],
)
async def test_cancel_with_no_background_response_sends_nothing(
    body: dict[str, Any], state: dict[str, Any]
) -> None:
    """The hub tells every failed turn's backend to cancel (BCK-33): with no
    background response running, this one sends nothing."""
    mock, agent = OpenAIMock(), openai_agent(model="gpt-5", body=body)
    async with client_for(mock.app) as client:
        await OpenAIResponsesBackend(client).cancel(
            agent, FakeTask(backend_state=state)
        )
    assert mock.requests == []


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


@pytest.mark.parametrize("started", ["abc", ["x"], {"id": 7}, {"id": ""}])
async def test_a_malformed_started_event_does_not_crash_the_turn(started: Any) -> None:
    done = {
        "id": "resp_1",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Hi"}],
            }
        ],
    }
    app = _sse_app(
        {"type": "response.created", "response": started},
        {"type": "response.completed", "response": done},
    )
    agent = openai_agent(model="gpt-5", stream=True, body=BACKGROUND)
    async with client_for(app, streaming=True) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert result.state is TaskState.COMPLETED
    assert text(result) == "Hi"


def _raw_path_app(paths: list[bytes]) -> Any:
    """An ASGI app that records each request's raw (still quoted) path."""

    async def app(scope: Any, receive: Any, send: Any) -> None:
        paths.append(scope["raw_path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    return app


async def test_an_odd_response_id_is_one_path_segment_and_cancel_never_raises() -> None:
    agent = openai_agent(model="gpt-5", body=BACKGROUND)
    paths: list[bytes] = []
    async with client_for(_raw_path_app(paths)) as client:
        backend = OpenAIResponsesBackend(client)
        for response_id in ("resp/../x?y#z", "bad\x00id"):
            task = FakeTask(backend_state={"response_id": response_id})
            await backend.cancel(agent, task)
    assert paths == [
        b"/v1/responses/resp%2F..%2Fx%3Fy%23z/cancel",
        b"/v1/responses/bad%00id/cancel",
    ]


async def test_cancel_swallows_an_invalid_url_error() -> None:
    agent = openai_agent(model="gpt-5", body=BACKGROUND)
    task = FakeTask(backend_state={"response_id": "resp_1"})

    async def post(*args: Any, **kwargs: Any) -> Any:
        raise httpx2.InvalidURL("x")

    async with client_for(OpenAIMock().app) as client:
        client.post = post  # type: ignore[method-assign]
        assert await OpenAIResponsesBackend(client).cancel(agent, task) is None


@pytest.mark.parametrize("response_id", [".", ".."])
async def test_a_dot_segment_response_id_posts_nothing(response_id: str) -> None:
    agent = openai_agent(model="gpt-5", body=BACKGROUND)
    paths: list[bytes] = []
    task = FakeTask(backend_state={"response_id": response_id})
    async with client_for(_raw_path_app(paths)) as client:
        assert await OpenAIResponsesBackend(client).cancel(agent, task) is None
    assert paths == []
