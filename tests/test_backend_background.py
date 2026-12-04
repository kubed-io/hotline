"""Polling a background response until it finishes."""

from __future__ import annotations

import json
from functools import partial
from typing import Any

import anyio
import pytest
from mock_backends import (
    FakeTask,
    N8nMock,
    OpenAIMock,
    client_for,
    n8n_agent,
    openai_agent,
    text,
)

from kubed.hotline.backends import openai_responses
from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend
from kubed.hotline.domain import TaskState

pytestmark = pytest.mark.unit

BACKGROUND = {"background": True}


async def test_a_background_response_is_polled_to_completion(monkeypatch) -> None:
    monkeypatch.setattr(openai_responses, "POLL_INTERVAL", 0)
    mock, agent = OpenAIMock(), openai_agent(model="gpt-5", body=BACKGROUND)
    async with client_for(mock.app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "Hi")
    assert result.state is TaskState.COMPLETED
    assert text(result) == "done"
    assert result.cursor == "resp_1"
    assert [(r.method, r.path) for r in mock.requests] == [
        ("POST", "/v1/responses"),
        ("GET", "/v1/responses/resp_1"),
        ("GET", "/v1/responses/resp_1"),
    ]
    assert all(r.headers["authorization"] == "Bearer sk-test" for r in mock.requests)


async def test_an_n8n_response_is_never_polled_whatever_background_says() -> None:
    """BCK-29: n8n answers completed, and a poll of its ids has no route."""
    mock = N8nMock()
    agent = n8n_agent(body={"background": True})
    async with client_for(mock.app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "Hi")
    assert result.state is TaskState.COMPLETED
    assert [(r.method, r.path) for r in mock.requests] == [
        ("POST", "/agent-webhook/assistant/responses")
    ]


async def test_a_poll_stops_at_the_agents_timeout(monkeypatch) -> None:
    monkeypatch.setattr(openai_responses, "POLL_INTERVAL", 0.01)
    agent = openai_agent(model="gpt-5", body=BACKGROUND, timeout=0.2)
    async with client_for(OpenAIMock(stuck=True).app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "Hi")
    assert result.state is TaskState.FAILED
    assert result.status_message == "the agent did not answer within 0.2 s"


async def test_cancelling_during_a_poll_cancels_the_response(monkeypatch) -> None:
    monkeypatch.setattr(openai_responses, "POLL_INTERVAL", 0.01)
    mock, agent = OpenAIMock(stuck=True), openai_agent(model="gpt-5", body=BACKGROUND)
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        async with anyio.create_task_group() as group:
            group.start_soon(partial(backend.send, agent, FakeTask(), "Hi"))
            while len(mock.requests) < 2:  # the POST, then at least one poll
                await anyio.sleep(0.01)
            group.cancel_scope.cancel()
    assert mock.cancelled == ["resp_1"]


def _post_only_app(answer: dict[str, Any], calls: list[tuple[str, str]]) -> Any:
    """An ASGI app that answers every POST with ``answer`` and records each call."""

    async def app(scope: Any, receive: Any, send: Any) -> None:
        calls.append((scope["method"], scope["path"]))
        head = {"type": "http.response.start", "status": 200}
        await send({**head, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": json.dumps(answer).encode()})

    return app


async def test_a_body_with_no_id_is_not_polled_at_the_previous_turns_id(
    monkeypatch,
) -> None:
    monkeypatch.setattr(openai_responses, "POLL_INTERVAL", 0)
    calls: list[tuple[str, str]] = []
    app = _post_only_app({"status": "queued"}, calls)
    agent = openai_agent(model="gpt-5", body=BACKGROUND, timeout=0.5)
    task = FakeTask(backend_state={"response_id": "resp_old"})
    async with client_for(app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, task, "Hi")
    assert calls == [("POST", "/v1/responses")]
    assert result.state in (TaskState.SUBMITTED, TaskState.WORKING)


async def test_a_response_id_that_cannot_be_polled_fails_the_turn(monkeypatch) -> None:
    monkeypatch.setattr(openai_responses, "POLL_INTERVAL", 0)
    calls: list[tuple[str, str]] = []
    app = _post_only_app({"id": "..", "status": "queued"}, calls)
    agent = openai_agent(model="gpt-5", body=BACKGROUND, timeout=0.5)
    async with client_for(app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "Hi")
    assert result.state is TaskState.FAILED
    assert result.status_message == "the agent's response id cannot be polled"
    assert calls == [("POST", "/v1/responses")]
