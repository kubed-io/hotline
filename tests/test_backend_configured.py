"""An agent from the config, reached through the registry the hub uses."""

from __future__ import annotations

import json
import logging

import httpx2
import pytest

from kubed.hotline.backends import BackendRegistry
from kubed.hotline.domain import TaskState
from kubed.hotline.main import build, create_app
from tests.fakes import load_file
from tests.mock_backends import FakeTask, N8nMock, OpenAIMock, client_for, text

pytestmark = pytest.mark.unit

# One n8n connection, serving each agent by its id (CFG-15, CFG-16). N8nMock serves
# the agent called "assistant", so the second agent is only here to share the backend.
N8N = {
    "name": "n8n",
    "kind": "openai_responses",
    "url": "http://n8n.example.com/agent-webhook/{agent_id}/responses",
    "approvals_url": "http://n8n.example.com/agent-webhook/{agent_id}/approvals",
    "continuity": "conversation",
    "auth": {"type": "bearer", "token": "n8n-token"},
}
ASSISTANT = {
    "name": "assistant",
    "description": "An n8n agent.",
    "backend": "n8n",
    "params": {"agent_id": "assistant"},
}
OPS = {**ASSISTANT, "name": "ops", "params": {"agent_id": "ops"}}


async def test_a_configured_agent_takes_a_turn_and_an_answer() -> None:
    mock = N8nMock()
    mcp = create_app({"backends": [N8N], "agents": [ASSISTANT, OPS]})
    async with client_for(mock.app) as client:
        mcp.override(httpx2.AsyncClient, client)
        line = await (await mcp.resolve(BackendRegistry)).line("assistant")
        asked = await line.send(FakeTask(), "send an email")
        waiting = FakeTask(
            backend_state=asked.backend_state, pending_inputs=asked.pending_inputs
        )
        one = await line.answer(waiting, {"call-1": True}, None)
    assert next(r.path for r in mock.requests) == (
        "/agent-webhook/assistant/responses"
    ), "the placeholder was filled from params, per agent"
    assert asked.state is TaskState.INPUT_REQUIRED
    assert asked.cursor == "conv_1"
    assert asked.pending_inputs[0].prompt.startswith("assistant asks to run")
    assert (one.state, text(one)) == (TaskState.INPUT_REQUIRED, "call-1 approved")
    assert all(r.headers["authorization"] == "Bearer n8n-token" for r in mock.requests)


@pytest.mark.parametrize(
    "levels",
    [{}, {"httpx2": "DEBUG", "httpcore2": "DEBUG"}],
    ids=["debug", "debug-and-levels"],
)
async def test_a_query_secret_is_in_no_log_record_at_debug(
    tmp_path, caplog, debug_logging, levels
) -> None:
    """httpx2 logs each request's full URL at INFO, and kubed-mcp opens it at DEBUG:
    an agent's ``params`` secret in the query (an Azure SAS ``sig``) is never logged,
    not even with ``logging.levels`` opening the client's loggers."""
    backend = {
        "name": "azure",
        "kind": "openai_responses",
        "url": "http://openai.example.com/v1/responses?sig={sig}",
        "model": "gpt-5",
    }
    agent = {
        "name": "assistant",
        "description": "An agent behind a SAS URL.",
        "backend": "azure",
        "params": {"sig": "env://SIG"},
    }
    text = json.dumps({"backends": [backend], "agents": [agent]})
    mcp = build(load_file(tmp_path, text, SIG="sv-secret-sig"))
    debug_logging(**levels)
    mock = OpenAIMock(require_auth=False)
    async with client_for(mock.app) as client:
        mcp.override(httpx2.AsyncClient, client)
        line = await (await mcp.resolve(BackendRegistry)).line("assistant")
        with caplog.at_level(logging.DEBUG):
            result = await line.send(FakeTask(), "hello")
    assert result.state is TaskState.COMPLETED
    assert mock.requests, "the turn reached the agent"
    assert logging.getLogger("kubed.hotline").isEnabledFor(logging.DEBUG)
    leaked = [r for r in caplog.records if "sv-secret-sig" in r.getMessage()]
    assert leaked == []


async def test_an_agent_sets_its_own_timeout_and_job_timeout() -> None:
    slow = {**ASSISTANT, "timeout": 900, "job_timeout": 7200}
    mcp = create_app({"backends": [N8N], "agents": [slow, OPS]})
    registry = await mcp.resolve(BackendRegistry)
    own, neighbour = registry.resolved("assistant"), registry.resolved("ops")
    assert (own.timeout, own.job_timeout) == (900, 7200)
    assert (neighbour.timeout, neighbour.job_timeout) == (300, 3600)
