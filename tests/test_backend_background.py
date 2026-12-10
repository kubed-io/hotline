"""Polling a background response until it finishes."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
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


async def test_a_poll_that_times_out_cancels_the_response_and_keeps_its_id(
    monkeypatch,
) -> None:
    monkeypatch.setattr(openai_responses, "POLL_INTERVAL", 0.01)
    monkeypatch.setattr(openai_responses, "CANCEL_TIMEOUT", 0.5)
    mock = OpenAIMock(stuck=True)
    agent = openai_agent(model="gpt-5", body=BACKGROUND, timeout=0.2)
    async with client_for(mock.app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "Hi")
    assert result.state is TaskState.FAILED
    assert result.status_message == "the agent did not answer within 0.2 s"
    assert result.backend_state["response_id"] == "resp_1"
    assert result.cursor == "resp_1"
    assert mock.cancelled == ["resp_1"]
    assert [r.path for r in mock.requests].count("/v1/responses/resp_1/cancel") == 1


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
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent's response is unfinished and has no id to follow",
    )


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


def _polled_app(
    status: int, body: bytes, calls: list[tuple[str, str]], kind: str
) -> Any:
    """An ASGI app whose POST starts ``resp_new`` queued, and whose every GET
    answers ``status`` with ``body`` of content type ``kind``."""

    async def app(scope: Any, receive: Any, send: Any) -> None:
        calls.append((scope["method"], scope["path"]))
        if scope["method"] == "POST":
            code, kind_, answer = 200, "application/json", QUEUED
        else:
            code, kind_, answer = status, kind, body
        head = {"type": "http.response.start", "status": code}
        await send({**head, "headers": [(b"content-type", kind_.encode())]})
        await send({"type": "http.response.body", "body": answer})

    return app


QUEUED = json.dumps({"id": "resp_new", "status": "queued", "output": []}).encode()
JSON = "application/json"


POLLED = [("POST", "/v1/responses"), ("GET", "/v1/responses/resp_new")]
CANCELLED = [*POLLED, ("POST", "/v1/responses/resp_new/cancel")]


@pytest.mark.parametrize(
    ("status", "body", "kind", "message", "expected"),
    [
        (
            500,
            json.dumps({"error": {"code": "server_error", "message": "boom"}}).encode(),
            JSON,
            "server_error: boom",
            CANCELLED,
        ),
        (200, b"not json", "text/plain", "the agent's response is not JSON", CANCELLED),
        (
            200,
            json.dumps(
                {"id": "resp_new", "status": "failed", "error": {"message": "boom"}}
            ).encode(),
            JSON,
            "boom",
            POLLED,
        ),
        (
            200,
            json.dumps(
                {
                    "id": "resp_new",
                    "status": "incomplete",
                    "incomplete_details": {"reason": "max_output_tokens"},
                }
            ).encode(),
            JSON,
            "incomplete: max_output_tokens",
            POLLED,
        ),
    ],
    ids=["http-500", "not-json", "failed", "incomplete"],
)
async def test_a_poll_that_ends_badly_fails_and_keeps_the_new_id(
    monkeypatch,
    status: int,
    body: bytes,
    kind: str,
    message: str,
    expected: list[tuple[str, str]],
) -> None:
    """BCK-16, BCK-18: a response the poll could not see finish is cancelled; one
    that finished, failed or incomplete, is not."""
    monkeypatch.setattr(openai_responses, "POLL_INTERVAL", 0)
    calls: list[tuple[str, str]] = []
    app = _polled_app(status, body, calls, kind)
    agent = openai_agent(model="gpt-5", body=BACKGROUND, timeout=0.5)
    task = FakeTask(backend_state={"response_id": "resp_old", "cursor": "resp_old"})
    async with client_for(app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, task, "Hi")
    assert (result.state, result.status_message) == (TaskState.FAILED, message)
    assert result.backend_state["response_id"] == "resp_new"
    assert calls == expected


async def test_a_poll_that_cannot_reach_the_agent_keeps_the_new_id(
    monkeypatch,
) -> None:
    monkeypatch.setattr(openai_responses, "POLL_INTERVAL", 0)
    calls: list[tuple[str, str]] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx2.Response(200, content=QUEUED)
        raise httpx2.ConnectError("connection refused", request=request)

    agent = openai_agent(model="gpt-5", body=BACKGROUND, timeout=0.5)
    task = FakeTask(backend_state={"response_id": "resp_old", "cursor": "resp_old"})
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as client:
        result = await OpenAIResponsesBackend(client).send(agent, task, "Hi")
    assert result.state is TaskState.FAILED
    assert result.status_message.startswith("could not reach the agent: ")
    assert result.backend_state["response_id"] == "resp_new"
    assert calls == CANCELLED


async def test_a_poll_that_loses_the_connection_cancels_the_response(
    monkeypatch,
) -> None:
    """BCK-14, BCK-16: a gateway cutting the poll leaves the response running."""
    monkeypatch.setattr(openai_responses, "POLL_INTERVAL", 0)
    calls: list[tuple[str, str]] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx2.Response(200, content=QUEUED)
        raise httpx2.ReadError("connection reset", request=request)

    agent = openai_agent(model="gpt-5", body=BACKGROUND, timeout=0.5)
    task = FakeTask(backend_state={"response_id": "resp_old", "cursor": "resp_old"})
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as client:
        result = await OpenAIResponsesBackend(client).send(agent, task, "Hi")
    assert result.state is TaskState.FAILED
    assert result.status_message.startswith("lost the connection to the agent: ")
    assert result.backend_state["response_id"] == "resp_new"
    assert calls == CANCELLED


DONE = json.dumps({"id": "resp_new", "status": "completed", "output": []}).encode()


def _scripted(
    calls: list[tuple[str, str]], *polls: httpx2.Response
) -> httpx2.MockTransport:
    """The POST starts ``resp_new`` queued, each GET answers the next of ``polls``,
    and a cancel is answered."""
    answers = iter(polls)

    def handle(request: httpx2.Request) -> httpx2.Response:
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            return next(answers)
        if request.url.path.endswith("/cancel"):
            return httpx2.Response(200, content=b"{}")
        return httpx2.Response(200, content=QUEUED)

    return httpx2.MockTransport(handle)


def _busy(retry_after: str | None) -> httpx2.Response:
    headers = {} if retry_after is None else {"retry-after": retry_after}
    return httpx2.Response(429, headers=headers, content=b"{}")


@pytest.mark.parametrize(
    "retry_after", ["0", "Wed, 21 Oct 2015 07:28:00 GMT", None, "soon"]
)
async def test_a_poll_answered_429_waits_and_polls_again(
    monkeypatch, retry_after: str | None
) -> None:
    """BCK-18: a busy agent is no failure; a past date waits nothing."""
    monkeypatch.setattr(openai_responses, "POLL_INTERVAL", 0)
    calls: list[tuple[str, str]] = []
    agent = openai_agent(model="gpt-5", body=BACKGROUND, timeout=0.5)
    transport = _scripted(calls, _busy(retry_after), httpx2.Response(200, content=DONE))
    async with httpx2.AsyncClient(transport=transport) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "Hi")
    assert result.state is TaskState.COMPLETED
    assert calls == [*POLLED, ("GET", "/v1/responses/resp_new")]


@pytest.mark.parametrize("retry_after", ["60", "9" * 400], ids=["60", "huge"])
async def test_a_429_wait_past_the_deadline_times_out_and_cancels(
    monkeypatch, retry_after: str
) -> None:
    monkeypatch.setattr(openai_responses, "POLL_INTERVAL", 0)
    monkeypatch.setattr(openai_responses, "CANCEL_TIMEOUT", 0.5)
    calls: list[tuple[str, str]] = []
    agent = openai_agent(model="gpt-5", body=BACKGROUND, timeout=0.5)
    transport = _scripted(calls, _busy(retry_after))
    async with httpx2.AsyncClient(transport=transport) as client:
        with anyio.fail_after(5):
            result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "Hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent did not answer within 0.5 s",
    )
    assert result.backend_state["response_id"] == "resp_new"
    assert calls == CANCELLED


async def test_a_429_on_the_first_post_fails_without_polling(monkeypatch) -> None:
    """Nothing runs yet, so there is nothing to wait for (BCK-17)."""
    monkeypatch.setattr(openai_responses, "POLL_INTERVAL", 0)
    calls: list[tuple[str, str]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        calls.append((request.method, request.url.path))
        return _busy("0")

    agent = openai_agent(model="gpt-5", body=BACKGROUND, timeout=0.5)
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "Hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent answered HTTP 429",
    )
    assert calls == [("POST", "/v1/responses")]


async def test_a_429_on_an_approval_answer_fails_without_polling(monkeypatch) -> None:
    """BCK-17/BCK-18: only a poll's 429 is a busy agent; an answer is a POST, so it
    fails and nothing is polled."""
    monkeypatch.setattr(openai_responses, "POLL_INTERVAL", 0)
    agent = n8n_agent(body=BACKGROUND)
    mock = N8nMock()
    async with client_for(mock.app) as client:
        asked = await OpenAIResponsesBackend(client).send(
            agent, FakeTask(), "send an email"
        )
    assert asked.state is TaskState.INPUT_REQUIRED
    task = FakeTask(
        backend_state=asked.backend_state, pending_inputs=asked.pending_inputs
    )
    calls: list[tuple[str, str]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        calls.append((request.method, request.url.path))
        return _busy("0")

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
        result = await OpenAIResponsesBackend(client).answer(
            agent, task, {"call-1": True}, None
        )
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent answered HTTP 429",
    )
    assert calls == [("POST", "/agent-webhook/assistant/approvals/run-1/call-1")]


@pytest.mark.parametrize(
    ("value", "wait"),
    [
        ("0", 0),
        ("7", 7),
        ("9" * 400, float("inf")),
        (" 7 ", 7),
        ("Wed, 21 Oct 2015 07:28:00 GMT", 0),
        ("Wed, 21 Oct 99999999999999999999 07:28:00 GMT", 3),  # 3.11: Overflow
        (None, 3),
        ("", 3),
        ("-1", 3),
        ("1.5", 3),
        ("soon", 3),
        ("٣", 3),  # a digit, but not an ASCII one
    ],
)
def test_retry_after_is_seconds_or_a_date_else_the_poll_interval(
    monkeypatch, value: str | None, wait: float
) -> None:
    monkeypatch.setattr(openai_responses, "POLL_INTERVAL", 3)
    assert openai_responses._retry_after(value) == wait


def test_a_future_retry_after_date_waits_until_then() -> None:
    later = datetime.now(UTC) + timedelta(seconds=30)
    wait = openai_responses._retry_after(format_datetime(later, usegmt=True))
    assert 25 < wait <= 30
