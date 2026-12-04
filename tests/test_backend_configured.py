"""An agent from the config, reached through the registry the hub uses."""

from __future__ import annotations

import httpx2
import pytest
from mock_backends import FakeTask, N8nMock, client_for, text

from kubed.hotline.backends import BackendRegistry
from kubed.hotline.domain import TaskState
from kubed.hotline.main import create_app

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
        one = await line.answer(waiting, "call-1", True, None)
    assert next(r.path for r in mock.requests) == (
        "/agent-webhook/assistant/responses"
    ), "the placeholder was filled from params, per agent"
    assert asked.state is TaskState.INPUT_REQUIRED
    assert asked.cursor == "conv_1"
    assert asked.pending_inputs[0].prompt.startswith("assistant asks to run")
    assert (one.state, text(one)) == (TaskState.INPUT_REQUIRED, "call-1 approved")
    assert all(r.headers["authorization"] == "Bearer n8n-token" for r in mock.requests)
