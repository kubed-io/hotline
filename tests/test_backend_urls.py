"""The URLs a turn builds below the configured ones keep the configured query."""

from __future__ import annotations

import json
from typing import Any

import httpx2
import pytest

from kubed.hotline.backends import openai_responses
from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend
from kubed.hotline.domain import PendingInput, TaskState
from tests.mock_backends import FakeTask, n8n_agent, openai_agent

pytestmark = pytest.mark.unit

BACKGROUND = {"background": True}
AZURE = "http://openai.example.com/openai/v1/responses?api-version=2025-04-01"


@pytest.mark.parametrize(
    ("base", "tail", "joined"),
    [
        (
            "http://a.example.com/v1/responses",
            "r1",
            "http://a.example.com/v1/responses/r1",
        ),
        ("http://a.example.com/v1/", "r1", "http://a.example.com/v1/r1"),
        ("http://a.example.com?x=1", "r1", "http://a.example.com/r1?x=1"),
        ("http://a.example.com/v1?x=1", "r1", "http://a.example.com/v1/r1?x=1"),
        (
            "http://a.example.com/v1?x=1",
            "r/c?s=2",
            "http://a.example.com/v1/r/c?x=1&s=2",
        ),
        ("http://a.example.com/v1", "r/c?s=2", "http://a.example.com/v1/r/c?s=2"),
        ("http://a.example.com/v1?x=1#f", "r#g", "http://a.example.com/v1/r?x=1"),
        (
            "http://a.example.com/v1?x=1",
            "run:1/c",
            "http://a.example.com/v1/run:1/c?x=1",
        ),
    ],
)
def test_join_appends_the_path_before_the_query(
    base: str, tail: str, joined: str
) -> None:
    assert openai_responses._join(base, tail) == joined


def _recorder(
    answer: dict[str, Any], urls: list[tuple[str, str]]
) -> httpx2.AsyncClient:
    """A client whose every request is recorded and answered ``answer``."""

    def handle(request: httpx2.Request) -> httpx2.Response:
        urls.append((request.method, str(request.url)))
        return httpx2.Response(200, content=json.dumps(answer).encode())

    return httpx2.AsyncClient(transport=httpx2.MockTransport(handle))


async def test_a_poll_keeps_the_configured_query(monkeypatch) -> None:
    monkeypatch.setattr(openai_responses, "POLL_INTERVAL", 0)
    urls: list[tuple[str, str]] = []
    agent = openai_agent(model="gpt-5", body=BACKGROUND, url=AZURE, timeout=0.5)
    answers = iter(
        [
            {"id": "resp_1", "status": "queued", "output": []},
            {"id": "resp_1", "status": "completed", "output": []},
        ]
    )

    def handle(request: httpx2.Request) -> httpx2.Response:
        urls.append((request.method, str(request.url)))
        return httpx2.Response(200, content=json.dumps(next(answers)).encode())

    transport = httpx2.MockTransport(handle)
    async with httpx2.AsyncClient(transport=transport) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "Hi")
    assert result.state is TaskState.COMPLETED
    assert urls == [
        ("POST", AZURE),
        (
            "GET",
            "http://openai.example.com/openai/v1/responses/resp_1"
            "?api-version=2025-04-01",
        ),
    ]


async def test_a_cancel_keeps_the_configured_query() -> None:
    urls: list[tuple[str, str]] = []
    agent = openai_agent(model="gpt-5", body=BACKGROUND, url=AZURE)
    task = FakeTask(backend_state={"response_id": "resp_1"})
    async with _recorder({}, urls) as client:
        await OpenAIResponsesBackend(client).cancel(agent, task)
    assert urls == [
        (
            "POST",
            "http://openai.example.com/openai/v1/responses/resp_1/cancel"
            "?api-version=2025-04-01",
        )
    ]


@pytest.mark.parametrize(
    ("approvals_url", "path", "url"),
    [
        (
            "http://n8n.example.com/hook/approvals?api-version=1",
            "run-1/call-1",
            "http://n8n.example.com/hook/approvals/run-1/call-1?api-version=1",
        ),
        (
            "http://n8n.example.com/hook/approvals",
            "run-1/call-1?sig=abc",
            "http://n8n.example.com/hook/approvals/run-1/call-1?sig=abc",
        ),
        (
            "http://n8n.example.com/hook/approvals?api-version=1",
            "run-1/call-1?sig=abc",
            "http://n8n.example.com/hook/approvals/run-1/call-1?api-version=1&sig=abc",
        ),
    ],
)
async def test_an_n8n_answer_keeps_both_queries(
    approvals_url: str, path: str, url: str
) -> None:
    urls: list[tuple[str, str]] = []
    agent = n8n_agent(approvals_url=approvals_url)
    task = FakeTask(
        backend_state={"approvals": {"call-1": {"kind": "n8n", "path": path}}},
        pending_inputs=[
            PendingInput(input_id="call-1", kind="approval", prompt="run it?")
        ],
    )
    done = {"id": "resp_2", "status": "completed", "output": []}
    async with _recorder(done, urls) as client:
        result = await OpenAIResponsesBackend(client).answer(
            agent, task, {"call-1": True}, None
        )
    assert result.state is TaskState.COMPLETED
    assert urls == [("POST", url)]
