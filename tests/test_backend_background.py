"""A background create is pending at once, and ``check`` reads where its job stands
(BCK-18, BCK-33)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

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
# What a pending create of ``resp_1`` leaves on its task.
STARTED = {"response_id": "resp_1", "cursor": "resp_1"}


def worker(**overrides: Any) -> Any:
    return openai_agent(model="gpt-5", body=BACKGROUND, **overrides)


def paths(mock: OpenAIMock) -> list[tuple[str, str]]:
    return [(r.method, r.path) for r in mock.requests]


async def test_a_background_create_is_pending_at_once() -> None:
    mock = OpenAIMock()
    async with client_for(mock.app) as client:
        result = await OpenAIResponsesBackend(client).send(worker(), FakeTask(), "Hi")
    assert result.job == "resp_1"
    assert result.backend_state["response_id"] == "resp_1"
    assert result.state is not TaskState.FAILED
    assert result.check_after is None
    assert paths(mock) == [("POST", "/v1/responses")], "no GET, no cancel"


async def test_an_n8n_response_is_never_pending_whatever_background_says() -> None:
    """BCK-29: n8n answers completed, and a check of its ids has no route."""
    mock = N8nMock()
    agent = n8n_agent(body={"background": True})
    async with client_for(mock.app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "Hi")
    assert (result.state, result.job) == (TaskState.COMPLETED, None)
    assert [(r.method, r.path) for r in mock.requests] == [
        ("POST", "/agent-webhook/assistant/responses")
    ]


def _answering(chunks: list[bytes], kind: str, calls: list[str]) -> Any:
    """An ASGI app that records each call's method and path, and answers every one
    with ``chunks`` as ``kind``."""

    async def app(scope: Any, receive: Any, send: Any) -> None:
        calls.append(f"{scope['method']} {scope['path']}")
        head = {"type": "http.response.start", "status": 200}
        await send({**head, "headers": [(b"content-type", kind.encode())]})
        for chunk in chunks:
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
        await send({"type": "http.response.body", "body": b""})

    return app


def _sse(event: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(event)}\n\n".encode()


UNFOLLOWED = "the agent's response is unfinished and has no id to follow"
# A streamed response that gave its id as it started.
RUNNING_S = {"id": "resp_s", "status": "in_progress", "output": []}


@pytest.mark.parametrize(
    ("chunks", "kind", "stream"),
    [
        ([json.dumps({"status": "queued"}).encode()], "application/json", False),
        (
            [
                _sse({"type": "response.created", "response": RUNNING_S}),
                _sse(
                    {
                        "type": "response.completed",
                        "response": {
                            "id": "resp_s",
                            "status": "in_progress",
                            "output": [],
                        },
                    }
                ),
            ],
            "text/event-stream",
            True,
        ),
    ],
    ids=["no-id", "streamed"],
)
async def test_an_unfinished_reply_with_no_id_or_streamed_fails(
    chunks: list[bytes], kind: str, stream: bool
) -> None:
    """BCK-18: nothing could check it. A previous turn's id is never taken for it."""
    calls: list[str] = []
    agent = worker(stream=stream, timeout=0.5)
    task = FakeTask(backend_state={"response_id": "resp_old"})
    async with client_for(_answering(chunks, kind, calls)) as client:
        result = await OpenAIResponsesBackend(client).send(agent, task, "Hi")
    assert (result.state, result.status_message, result.job) == (
        TaskState.FAILED,
        UNFOLLOWED,
        None,
    )
    assert calls == ["POST /v1/responses"]


async def test_a_response_id_that_cannot_be_checked_fails_the_turn() -> None:
    calls: list[str] = []
    answer = [json.dumps({"id": "..", "status": "queued"}).encode()]
    app = _answering(answer, "application/json", calls)
    async with client_for(app) as client:
        result = await OpenAIResponsesBackend(client).send(
            worker(timeout=0.5), FakeTask(), "Hi"
        )
    assert (result.state, result.job) == (TaskState.FAILED, None)
    assert result.status_message == "the agent's response id cannot be checked"
    assert calls == ["POST /v1/responses"]


async def test_timeout_bounds_each_request() -> None:
    """BCK-14: ``timeout`` is one request's limit, never the job's. A real-time
    contract: 0.4 s a request under a 0.5 s timeout, 1.6 s in all, which no limit on
    the whole would allow."""
    mock = OpenAIMock()
    mock.delay = 0.4
    agent = worker(timeout=0.5)
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        sent = await backend.send(agent, FakeTask(), "Hi")
        task = FakeTask(backend_state=sent.backend_state)
        first = await backend.check(agent, task)
        second = await backend.check(agent, task)
        mock.finish("resp_1")
        third = await backend.check(agent, task)
    assert (sent.job, first.job, second.job) == ("resp_1", "resp_1", "resp_1")
    assert (third.state, text(third), third.job) == (TaskState.COMPLETED, "done", None)


async def test_check_maps_a_finished_response() -> None:
    mock = OpenAIMock()
    mock.finish("resp_1")
    async with client_for(mock.app) as client:
        result = await OpenAIResponsesBackend(client).check(
            worker(), FakeTask(backend_state=STARTED)
        )
    assert (result.state, text(result)) == (TaskState.COMPLETED, "done")
    assert (result.job, result.cursor) == (None, "resp_1")
    (seen,) = mock.requests
    assert (seen.method, seen.path) == ("GET", "/v1/responses/resp_1")
    assert seen.headers["authorization"] == "Bearer sk-test"


async def test_check_stays_pending_while_unfinished() -> None:
    mock = OpenAIMock()
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        sent = await backend.send(worker(), FakeTask(), "Hi")
        result = await backend.check(
            worker(), FakeTask(backend_state=sent.backend_state)
        )
    assert result.state is TaskState.WORKING
    assert (result.job, result.backend_state["response_id"]) == ("resp_1", "resp_1")
    assert paths(mock) == [("POST", "/v1/responses"), ("GET", "/v1/responses/resp_1")]


async def test_a_429_is_pending_with_its_retry_after() -> None:
    mock = OpenAIMock()
    mock.finish("resp_1")
    mock.script(429, {"retry-after": "7"})
    async with client_for(mock.app) as client:
        result = await OpenAIResponsesBackend(client).check(
            worker(), FakeTask(backend_state=STARTED)
        )
    assert result.state is not TaskState.FAILED
    assert (result.job, result.check_after) == ("resp_1", 7.0)
    assert result.backend_state == STARTED


def _refused(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("connection refused", request=request)


@pytest.mark.parametrize("trouble", ["503", "connect", "timeout"])
async def test_a_5xx_or_a_lost_connection_is_pending(trouble: str) -> None:
    """BCK-33: checked again later, as if unfinished; the job limit bounds it."""
    mock = OpenAIMock()
    mock.finish("resp_1")
    agent = worker(timeout=0.05)
    if trouble == "503":
        mock.script(503)
    if trouble == "timeout":
        mock.delay = 0.1
    transport: Any = (
        httpx2.MockTransport(_refused)
        if trouble == "connect"
        else httpx2.ASGITransport(mock.app)
    )
    async with httpx2.AsyncClient(transport=transport) as client:
        result = await OpenAIResponsesBackend(client).check(
            agent, FakeTask(backend_state=STARTED)
        )
    assert result.state is not TaskState.FAILED
    assert (result.job, result.check_after) == ("resp_1", None)
    assert result.backend_state == STARTED
    assert mock.cancelled == []


async def test_a_missing_response_fails_the_turn() -> None:
    mock = OpenAIMock()
    task = FakeTask(backend_state={"response_id": "resp_9", "cursor": "resp_9"})
    async with client_for(mock.app) as client:
        result = await OpenAIResponsesBackend(client).check(worker(), task)
    assert (result.state, result.status_message, result.job) == (
        TaskState.FAILED,
        "response_not_found: response_not_found",
        None,
    )
    assert result.backend_state["response_id"] == "resp_9"
    assert paths(mock) == [("GET", "/v1/responses/resp_9")], "the hub cancels"


async def test_a_redirect_on_check_is_not_followed() -> None:
    """BCK-14: a client that would follow one is never let to."""
    mock = OpenAIMock()
    mock.finish("resp_1")
    mock.script(302, {"location": "http://elsewhere.example.com/v1/responses/resp_1"})
    transport = httpx2.ASGITransport(mock.app)
    async with httpx2.AsyncClient(transport=transport, follow_redirects=True) as client:
        result = await OpenAIResponsesBackend(client).check(
            worker(), FakeTask(backend_state=STARTED)
        )
    assert (result.state, result.status_message, result.job) == (
        TaskState.FAILED,
        "the agent answered HTTP 302; redirects are not followed",
        None,
    )
    assert [(r.host, r.path) for r in mock.requests] == [
        ("openai.example.com", "/v1/responses/resp_1")
    ]


async def test_a_payload_is_mapped_without_a_request() -> None:
    """BCK-35: an event's whole response is read as a check's answer would be."""
    mock = OpenAIMock()
    done = {
        "id": "resp_1",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "from the event"}],
            }
        ],
    }
    running = {"id": "resp_1", "status": "in_progress", "output": []}
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        task = FakeTask(backend_state=STARTED)
        finished = await backend.check(worker(), task, payload=done)
        unfinished = await backend.check(worker(), task, payload=running)
    assert (finished.state, text(finished), finished.job) == (
        TaskState.COMPLETED,
        "from the event",
        None,
    )
    assert (unfinished.state, unfinished.job) == (TaskState.WORKING, "resp_1")
    assert mock.requests == []


async def test_a_429_on_the_first_post_fails_and_is_not_pending() -> None:
    """Nothing runs yet, so there is nothing to wait for (BCK-17)."""
    calls: list[tuple[str, str]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        calls.append((request.method, request.url.path))
        return httpx2.Response(429, headers={"retry-after": "0"}, content=b"{}")

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
        result = await OpenAIResponsesBackend(client).send(
            worker(timeout=0.5), FakeTask(), "Hi"
        )
    assert (result.state, result.status_message, result.job) == (
        TaskState.FAILED,
        "the agent answered HTTP 429",
        None,
    )
    assert calls == [("POST", "/v1/responses")]


async def test_a_429_on_an_approval_answer_fails_and_is_not_pending() -> None:
    """BCK-17: only a check's 429 is a busy agent; an answer is a POST, so it
    fails."""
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
        return httpx2.Response(429, headers={"retry-after": "0"}, content=b"{}")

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
        ("Wed, 21 Oct 99999999999999999999 07:28:00 GMT", None),  # 3.11: Overflow
        (None, None),
        ("", None),
        ("-1", None),
        ("1.5", None),
        ("soon", None),
        ("٣", None),  # a digit, but not an ASCII one
    ],
)
def test_retry_after_is_seconds_or_a_date_else_none(
    value: str | None, wait: float | None
) -> None:
    assert openai_responses._retry_after(value) == wait


def test_a_future_retry_after_date_waits_until_then() -> None:
    later = datetime.now(UTC) + timedelta(seconds=30)
    wait = openai_responses._retry_after(format_datetime(later, usegmt=True))
    assert wait is not None and 25 < wait <= 30
