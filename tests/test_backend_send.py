"""Sending a turn to an OpenAI-style endpoint and to an n8n Agent."""

from __future__ import annotations

from typing import Any

import httpx2
import pytest
from pydantic import SecretStr

from kubed.hotline.backends import AgentAuth
from kubed.hotline.backends.openai_responses import (
    OpenAIResponsesBackend,
    auth_headers,
    request_body,
)
from kubed.hotline.domain import TaskState
from tests.mock_backends import (
    FakeTask,
    N8nMock,
    OpenAIMock,
    bearer,
    client_for,
    n8n_agent,
    openai_agent,
    text,
)

pytestmark = pytest.mark.unit

# Hotline's metadata for ``FakeTask()`` (BCK-3).
HOTLINE = {
    "hotline_context_id": "ctx_1",
    "hotline_task_id": "tsk_1",
    "hotline_sender": "default/alice",
    "hotline_tenant": "default",
}


def test_auth_headers() -> None:
    header = AgentAuth(type="header", header="X-Api-Key", token=SecretStr("k-1"))
    assert auth_headers(openai_agent()) == {"Authorization": "Bearer sk-test"}
    assert auth_headers(openai_agent(auth=header)) == {"X-Api-Key": "k-1"}
    assert auth_headers(openai_agent(auth=AgentAuth())) == {}


def test_request_body_puts_hotlines_keys_over_the_agents_body() -> None:
    agent = openai_agent(model="gpt-5", body={"input": "x", "model": "y", "top_p": 1})
    task = FakeTask()
    assert request_body(agent, "hello", None, task) == {
        "input": "hello",
        "model": "gpt-5",
        "top_p": 1,
        "stream": False,
        "metadata": HOTLINE,
    }
    assert request_body(agent, "hello", "resp_1", task)["previous_response_id"] == (
        "resp_1"
    )
    assert request_body(n8n_agent(), "hello", "conv_1", task)["conversation"] == (
        "conv_1"
    )


def test_hotlines_metadata_wins_a_clash() -> None:
    own = {"team": "ops", "hotline_task_id": "tsk_theirs"}
    agent = openai_agent(body={"metadata": own})
    assert request_body(agent, "hi", None, FakeTask())["metadata"] == {
        "team": "ops",
        **HOTLINE,
    }


def test_metadata_false_sends_only_the_agents_own() -> None:
    own = openai_agent(metadata=False, body={"metadata": {"team": "ops"}})
    assert request_body(own, "hi", None, FakeTask())["metadata"] == {"team": "ops"}
    assert "metadata" not in request_body(
        openai_agent(metadata=False), "hi", None, FakeTask()
    )


def test_request_body_leaves_the_resolved_config_as_it_was() -> None:
    """The resolved config shares its nested values with the backends entry."""
    tools = [{"type": "mcp", "server_label": "ops"}]
    agent = openai_agent(model="gpt-5", body={"tools": tools, "input": "x"})
    before = agent.model_dump()
    body = request_body(agent, "hello", "resp_1", FakeTask())
    body["tools"][0]["server_label"] = "changed"
    assert body["tools"] is not agent.body["tools"]
    assert agent.model_dump() == before


async def test_the_first_turn_sends_body_then_hotlines_keys_and_no_cursor() -> None:
    mock = OpenAIMock()
    body = {"instructions": "Be brief.", "input": "x", "stream": True, "model": "y"}
    agent = openai_agent(model="gpt-5", body=body)
    async with client_for(mock.app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hello")
    (sent,) = mock.requests
    assert (sent.method, sent.path) == ("POST", "/v1/responses")
    assert sent.json == {
        "instructions": "Be brief.",
        "input": "hello",
        "model": "gpt-5",
        "stream": False,
        "metadata": HOTLINE,
    }
    assert sent.headers["authorization"] == "Bearer sk-test"
    assert sent.headers["content-type"] == "application/json"
    assert result.state is TaskState.COMPLETED
    assert result.cursor == "resp_1"
    assert agent.body == body, "the resolved config is never changed"


async def test_header_auth_sends_the_bare_token_and_none_sends_nothing() -> None:
    mock = OpenAIMock(require_auth=False)
    header = AgentAuth(type="header", header="X-Api-Key", token=SecretStr("k-1"))
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        await backend.send(openai_agent(model="gpt-5", auth=header), FakeTask(), "a")
        await backend.send(
            openai_agent(model="gpt-5", auth=AgentAuth()), FakeTask(), "b"
        )
    first, second = mock.requests
    assert first.headers["x-api-key"] == "k-1"
    assert "authorization" not in first.headers
    assert "authorization" not in second.headers
    assert "x-api-key" not in second.headers


async def test_one_backend_serves_every_agent_of_its_kind() -> None:
    openai, n8n = OpenAIMock(), N8nMock()
    mounts = {
        "all://openai.example.com": httpx2.ASGITransport(openai.app),
        "all://n8n.example.com": httpx2.ASGITransport(n8n.app),
    }
    async with httpx2.AsyncClient(mounts=mounts) as client:
        backend = OpenAIResponsesBackend(client)
        first = await backend.send(openai_agent(model="gpt-5"), FakeTask(), "hello")
        second = await backend.send(n8n_agent(), FakeTask(), "hello")
    assert (first.cursor, second.cursor) == ("resp_1", "conv_1")
    assert openai.requests[0].headers["authorization"] == "Bearer sk-test"
    assert n8n.requests[0].headers["authorization"] == "Bearer n8n-token"


async def test_previous_response_id_continues_an_openai_conversation() -> None:
    mock, agent = OpenAIMock(), openai_agent(model="gpt-5")
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        first = await backend.send(agent, FakeTask(), "hello")
        again = FakeTask(backend_state={"cursor": first.cursor})
        second = await backend.send(agent, again, "again")
    assert mock.requests[1].json["previous_response_id"] == "resp_1"
    assert "conversation" not in mock.requests[1].json
    assert text(second) == "turn 2"


async def test_conversation_continues_an_n8n_agent() -> None:
    mock, agent = N8nMock(), n8n_agent()
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        first = await backend.send(agent, FakeTask(), "hello")
        again = FakeTask(backend_state={"cursor": first.cursor})
        second = await backend.send(agent, again, "again")
    assert "conversation" not in mock.requests[0].json
    assert mock.requests[1].json["conversation"] == "conv_1"
    assert "previous_response_id" not in mock.requests[1].json
    assert text(second) == "turn 2 of conv_1"


async def test_a_first_turn_makes_a_conversation_when_conversations_url_is_set() -> (
    None
):
    mock = OpenAIMock()
    agent = openai_agent(
        model="gpt-5",
        continuity="conversation",
        conversations_url="http://openai.example.com/v1/conversations",
    )
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        first = await backend.send(agent, FakeTask(), "hello")
        again = FakeTask(backend_state={"cursor": first.cursor})
        await backend.send(agent, again, "again")
    made, turn, next_turn = mock.requests
    assert (made.method, made.path) == ("POST", "/v1/conversations")
    assert made.headers["authorization"] == "Bearer sk-test"
    assert turn.json["conversation"] == "conv_1"
    assert "previous_response_id" not in turn.json
    assert first.state is TaskState.COMPLETED
    assert (first.cursor, first.backend_state["conversation_id"]) == (
        "conv_1",
        "conv_1",
    )
    assert next_turn.path == "/v1/responses", "a later turn makes no conversation"
    assert next_turn.json["conversation"] == "conv_1"


async def test_without_conversations_url_a_first_turn_sends_no_conversation() -> None:
    mock = OpenAIMock()
    agent = openai_agent(model="gpt-5", continuity="conversation")
    async with client_for(mock.app) as client:
        await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hello")
    (turn,) = mock.requests
    assert "conversation" not in turn.json
    assert "previous_response_id" not in turn.json


async def test_a_turn_that_fails_after_the_conversation_keeps_its_id() -> None:
    agent = openai_agent(
        continuity="conversation",
        conversations_url="http://openai.example.com/v1/conversations",
    )  # no model: the mock refuses the turn, after the conversation was made
    async with client_for(OpenAIMock().app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert result.state is TaskState.FAILED
    assert result.cursor == "conv_1"


async def test_a_conversation_that_cannot_be_made_fails_the_turn() -> None:
    agent = openai_agent(
        model="gpt-5",
        auth=bearer("wrong"),
        continuity="conversation",
        conversations_url="http://openai.example.com/v1/conversations",
    )
    mock = OpenAIMock()
    async with client_for(mock.app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert result.state is TaskState.FAILED
    assert result.status_message.startswith("invalid_api_key")
    assert [r.path for r in mock.requests] == ["/v1/conversations"]


async def test_n8n_drops_previous_response_id_so_the_conversation_restarts() -> None:
    mock, agent = N8nMock(), n8n_agent(continuity="previous_response_id")
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        first = await backend.send(agent, FakeTask(), "hello")
        again = FakeTask(backend_state={"cursor": first.cursor})
        second = await backend.send(agent, again, "again")
    assert text(second) == "turn 1 of conv_2"


async def test_a_lost_n8n_conversation_fails_and_forgets_the_context() -> None:
    lost = FakeTask(backend_state={"cursor": "conv_gone"})
    async with client_for(N8nMock().app) as client:
        result = await OpenAIResponsesBackend(client).send(n8n_agent(), lost, "hi")
    assert result.state is TaskState.FAILED
    assert result.forget_context
    assert "start a new conversation" in result.status_message


async def test_n8n_refuses_stream() -> None:
    agent = n8n_agent(stream=True)
    async with client_for(N8nMock().app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert result.state is TaskState.FAILED
    assert result.status_message.startswith("unsupported_parameter: ")


async def test_an_unparseable_body_fails() -> None:
    agent = openai_agent(model="gpt-5")
    async with client_for(OpenAIMock().app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "garbage")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent's response is not JSON",
    )


async def test_a_slow_agent_times_out() -> None:
    agent = openai_agent(model="gpt-5", timeout=0.05)
    async with client_for(OpenAIMock().app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hang")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent did not answer within 0.05 s",
    )


async def test_an_unreachable_agent_fails_without_leaking_userinfo() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError(
            "connect to https://bot:hunter2@openai.example.com failed", request=request
        )

    agent = openai_agent(model="gpt-5")
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(refuse)) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert result.state is TaskState.FAILED
    assert result.status_message.startswith("could not reach the agent: ")
    assert "hunter2" not in result.status_message


CONNECT_ERRORS = [
    httpx2.ConnectError,
    httpx2.ConnectTimeout,
    httpx2.PoolTimeout,
    httpx2.ProxyError,
    httpx2.UnsupportedProtocol,
]
LOST_ERRORS = [httpx2.ReadError, httpx2.WriteError, httpx2.RemoteProtocolError]


@pytest.mark.parametrize("error", CONNECT_ERRORS + LOST_ERRORS)
@pytest.mark.parametrize("conversation", [False, True], ids=["turn", "conversation"])
async def test_a_transport_error_says_whether_the_agent_was_reached(
    error: type[httpx2.TransportError], conversation: bool
) -> None:
    """BCK-14: connecting failed, or the connection was lost after the request."""

    def cut(request: httpx2.Request) -> httpx2.Response:
        raise error("at https://bot:hunter2@openai.example.com", request=request)

    made = {
        "continuity": "conversation",
        "conversations_url": "http://openai.example.com/v1/conversations",
    }
    agent = openai_agent(model="gpt-5", **(made if conversation else {}))
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(cut)) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    said = (
        "could not reach the agent: "
        if error in CONNECT_ERRORS
        else "lost the connection to the agent: "
    )
    assert result.state is TaskState.FAILED
    assert result.status_message.startswith(said)
    assert "hunter2" not in result.status_message


@pytest.mark.parametrize("error", [httpx2.ReadTimeout, httpx2.WriteTimeout])
@pytest.mark.parametrize("conversation", [False, True], ids=["turn", "conversation"])
async def test_a_timeout_reads_as_a_slow_agent(
    error: type[httpx2.TransportError], conversation: bool
) -> None:
    """BCK-14: a read or write timeout is a slow agent, with no text from the error."""

    def cut(request: httpx2.Request) -> httpx2.Response:
        raise error("at https://bot:hunter2@openai.example.com", request=request)

    made = {
        "continuity": "conversation",
        "conversations_url": "http://openai.example.com/v1/conversations",
    }
    agent = openai_agent(model="gpt-5", **(made if conversation else {}))
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(cut)) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert result.state is TaskState.FAILED
    assert result.status_message == (
        f"the agent took too long to answer ({error.__name__})"
    )


def _mover(calls: list[str]) -> httpx2.MockTransport:
    """Every request is answered with a 307 to another host."""

    def move(request: httpx2.Request) -> httpx2.Response:
        calls.append(str(request.url))
        elsewhere = {"location": "http://elsewhere.example.com/v1/responses"}
        return httpx2.Response(307, headers=elsewhere)

    return httpx2.MockTransport(move)


# BCK-14: a custom auth header would survive a cross-origin redirect. Each client
# below would follow one: the backend never lets it.
API_KEY = AgentAuth(type="header", header="api-key", token=SecretStr("k"))


async def test_a_redirect_is_a_failed_turn_and_never_followed() -> None:
    calls: list[str] = []
    agent = openai_agent(model="gpt-5", auth=API_KEY)
    transport = _mover(calls)
    async with httpx2.AsyncClient(transport=transport, follow_redirects=True) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent answered HTTP 307; redirects are not followed",
    )
    assert calls == ["http://openai.example.com/v1/responses"]


async def test_a_redirected_conversations_url_is_never_followed() -> None:
    calls: list[str] = []
    agent = openai_agent(
        model="gpt-5",
        auth=API_KEY,
        continuity="conversation",
        conversations_url="http://openai.example.com/v1/conversations",
    )
    transport = _mover(calls)
    async with httpx2.AsyncClient(transport=transport, follow_redirects=True) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent answered HTTP 307; redirects are not followed",
    )
    assert calls == ["http://openai.example.com/v1/conversations"]


async def test_a_redirected_cancel_is_never_followed() -> None:
    calls: list[str] = []
    agent = openai_agent(model="gpt-5", auth=API_KEY, body={"background": True})
    task = FakeTask(backend_state={"response_id": "resp_1"})
    transport = _mover(calls)
    async with httpx2.AsyncClient(transport=transport, follow_redirects=True) as client:
        await OpenAIResponsesBackend(client).cancel(agent, task)
    assert calls == ["http://openai.example.com/v1/responses/resp_1/cancel"]


def _gzip_app(answer: bytes) -> Any:
    """An ASGI app that says its every answer is gzip, and sends ``answer`` raw."""

    async def app(scope: Any, receive: Any, send: Any) -> None:
        headers = [
            (b"content-type", b"application/json"),
            (b"content-encoding", b"gzip"),
        ]
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": answer})

    return app


UNREADABLE = "the agent's response could not be read: "


async def test_a_body_that_cannot_be_decoded_fails_naming_the_error_only() -> None:
    agent = openai_agent(model="gpt-5", timeout=2)
    async with client_for(_gzip_app(b"sk-test is not gzip")) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        UNREADABLE + "DecodingError",
    )


async def test_a_conversation_that_cannot_be_decoded_fails_the_turn() -> None:
    agent = openai_agent(
        model="gpt-5",
        timeout=2,
        continuity="conversation",
        conversations_url="http://openai.example.com/v1/conversations",
    )
    async with client_for(_gzip_app(b"not gzip")) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        UNREADABLE + "DecodingError",
    )


async def test_a_url_the_client_refuses_fails_naming_the_error_only() -> None:
    """A NUL in the host passes the config's check, and httpx2 refuses it."""
    mock = OpenAIMock()
    agent = openai_agent(
        model="gpt-5", timeout=2, url="http://open\x00ai.example.com/v1"
    )
    async with client_for(mock.app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        UNREADABLE + "InvalidURL",
    )
    assert mock.requests == []


async def test_a_conversations_url_the_client_refuses_fails_the_turn() -> None:
    mock = OpenAIMock()
    agent = openai_agent(
        model="gpt-5",
        timeout=2,
        continuity="conversation",
        conversations_url="http://open\x00ai.example.com/v1/conversations",
    )
    async with client_for(mock.app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        UNREADABLE + "InvalidURL",
    )
    assert mock.requests == []


async def test_an_error_echoing_the_token_is_redacted() -> None:
    agent = openai_agent(model="gpt-5")
    async with client_for(OpenAIMock().app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, FakeTask(), "leak")
    assert result.state is TaskState.FAILED
    assert "sk-test" not in result.status_message
    assert "pw@" not in result.status_message


async def test_a_failed_turn_keeps_the_tasks_state_and_cursor() -> None:
    agent = openai_agent(model="gpt-5")
    task = FakeTask(backend_state={"cursor": "resp_0", "response_id": "resp_0"})
    async with client_for(OpenAIMock().app) as client:
        result = await OpenAIResponsesBackend(client).send(agent, task, "hi")
    assert result.status_message.startswith("previous_response_not_found")
    assert result.backend_state == {"cursor": "resp_0", "response_id": "resp_0"}
    assert result.cursor == "resp_0"
