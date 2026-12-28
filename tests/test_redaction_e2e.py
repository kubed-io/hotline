"""End to end: a gated tool call's arguments, the tool items a turn ends with, and
the agent's replies never show a caller the agent's secrets or a URL's userinfo
(#103, BCK-15).

The agent is n8n behind ``N8nMock``, its token given as written and its URL's ``sig``
as a ``file://`` reference in ``params`` (CFG-21); the gated call's arguments and every
reply quote all three secrets.
Every surface a caller reads is collected and searched: ``send_message``'s result and
a read of ``a2a://tasks/`` (path B), the form and the task status of a parked MCP
task (path A), and the JSON-RPC answers of ``SendMessage`` and ``GetTask`` on A2A.

Nothing inside Hotline is faked: the only override is the backend's HTTP client.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastmcp_tasks.client import call_tool_task
from kubed.mcp.protocol import types

from kubed.hotline.main import build
from tests.a2a_client import rpc
from tests.fakes import load_file, until
from tests.mock_backends import N8nMock
from tests.served import ENDS, N8N_AGENTS, N8N_BACKENDS, config, serving

pytestmark = pytest.mark.unit

TOKEN = "n8n-token"  # what N8nMock requires: the agent's token
SIG = "sv-n8n-sig"  # the agent's params credential, given as a reference
PASSWORD = "hunter2"  # a URL's userinfo in the arguments
SECRETS = (TOKEN, SIG, PASSWORD)

ARGUMENTS = {
    "to": "ana@example.com",
    "api_key": TOKEN,
    "query": f"sig={SIG}",
    "hook": f"https://bot:{PASSWORD}@hooks.example.com/x",
}
# A tool item the answered turn ends with: an artifact quoting the same arguments.
CALLED = {
    "type": "function_call",
    "id": "fc_1",
    "call_id": "call-9",
    "name": "send_email",
    "arguments": json.dumps(ARGUMENTS),
    "status": "completed",
}
# What the agent adds to every reply: the same secrets, in its own words.
REPLY = f" Sent with {TOKEN} and {SIG} via {ARGUMENTS['hook']}."
PATH = "/agents/default/assistant/a2a"


@pytest.fixture
def secret_app(engine, tmp_path) -> Any:
    """``n8n_config``'s server with the token, and a ``sig`` in the URL given as a
    ``file://`` reference, loaded from a file as only a reference can be."""
    [backend], [agent] = N8N_BACKENDS, N8N_AGENTS
    text = json.dumps(
        {
            **config(engine),
            "backends": [
                {
                    **backend,
                    "url": f"{backend['url']}?sig={{sig}}",
                    "auth": {"type": "bearer", "token": TOKEN},
                }
            ],
            "agents": [{**agent, "params": {"sig": f"file://{tmp_path}/sig"}}],
        }
    )
    (tmp_path / "sig").write_text(SIG)
    return build(load_file(tmp_path, text))


def mock() -> N8nMock:
    n8n = N8nMock()
    n8n.arguments = dict(ARGUMENTS)
    n8n.answered_items = [CALLED]
    n8n.adds = REPLY
    return n8n


def leaked(*seen: str) -> list[str]:
    """The secrets any of ``seen`` shows."""
    return [secret for secret in SECRETS if any(secret in text for text in seen)]


def shown(result: Any) -> str:
    """Everything a tool result shows: its content and its structured content."""
    texts = [c.text for c in result.content if isinstance(c, types.TextContent)]
    return "\n".join([*texts, json.dumps(result.structured_content)])


async def test_mcp_shows_no_secret_of_an_approvals_arguments(
    secret_app, tmp_path
) -> None:
    """Path B: the pending inputs, their value schemas and the status, as the call
    returns them and as ``a2a://tasks/`` reads them; then the answered turn's tool
    item, an artifact. ``sig``'s file is gone by the answer: the value read at the
    start is still scrubbed (CFG-21)."""
    app = secret_app
    async with serving(app, mock()) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            sent = await client.call_tool(
                "send_message", {"to": "assistant", "message": "send an email"}
            )
            asked = sent.structured_content
            read = await client.read_resource(f"a2a://tasks/{asked['task_id']}")
            (tmp_path / "sig").unlink()
            answer = {
                "to": "assistant",
                "task_id": asked["task_id"],
                "inputs": {"call-1": True, "call-2": True},
            }
            done = await client.call_tool("send_message", answer)
            reread = await client.read_resource(f"a2a://tasks/{asked['task_id']}")
    assert asked["state"] == "input_required"
    assert done.structured_content["state"] == "completed"
    seen = [shown(sent), read[0].text, shown(done), reread[0].text]
    assert leaked(*seen) == []
    # Redacted, not dropped: the caller still sees what the call does.
    prompt = asked["pending_inputs"][0]["prompt"]
    assert "https://***@hooks.example.com/x" in prompt
    assert '"api_key": "***"' in prompt
    assert asked["pending_inputs"][0]["value_schema"]["title"] == prompt
    [artifact] = done.structured_content["artifacts"]
    assert '"api_key": "***"' in artifact["parts"][0]["data"]["arguments"]
    # The replies, both turns'.
    redacted = " Sent with *** and *** via https://***@hooks.example.com/x."
    assert asked["message"] == f"I need approval.{redacted}"
    assert done.structured_content["message"].endswith(redacted)


async def test_a_parked_mcp_task_shows_no_secret(secret_app) -> None:
    """Path A: the form's message and its schema's titles, in the elicitation the
    client is handed and in ``tasks/get``'s ``inputRequests``."""
    forms: list[types.ElicitRequestFormParams] = []

    async def accept(message: str, response_type: Any, params: Any, context: Any):
        forms.append(params)
        return types.ElicitResult(
            action="accept", content={"call-1": True, "call-2": True}
        )

    app = secret_app
    async with (
        serving(app, mock()) as served,
        served.mcp(elicitation_handler=accept) as client,
    ):
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "send an email"}
            )
            statuses: list[Any] = []

            async def parked() -> bool:
                statuses[:] = [await task.status()]
                return statuses[0].status == "input_required"

            await until(parked, timeout=ENDS)
            result = await task.result()
    [form] = forms
    assert "https://***@hooks.example.com/x" in form.message
    seen = [
        form.message,
        json.dumps(form.requested_schema),
        statuses[0].model_dump_json(),
        shown(result),
    ]
    assert leaked(*seen) == []


async def test_a2a_shows_no_secret_of_an_approvals_arguments(secret_app) -> None:
    """``SendMessage``'s data parts, ``GetTask``, and the answered turn's artifact,
    on the JSON-RPC wire."""
    app = secret_app
    ask = {
        "message": {
            "messageId": "m1",
            "role": "ROLE_USER",
            "parts": [{"text": "send an email"}],
        }
    }
    async with serving(app, mock()) as served:
        async with asyncio.timeout(ENDS):
            sent = await rpc(served.http, "SendMessage", ask, path=PATH)
            task = sent.json()["result"]["task"]
            got = await rpc(served.http, "GetTask", {"id": task["id"]}, path=PATH)
            answer = {
                "message": {
                    "messageId": "m2",
                    "role": "ROLE_USER",
                    "taskId": task["id"],
                    "parts": [{"data": {"inputs": {"call-1": True, "call-2": True}}}],
                }
            }
            done = await rpc(served.http, "SendMessage", answer, path=PATH)
    assert task["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
    assert done.json()["result"]["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
    data = [p["data"] for p in task["status"]["message"]["parts"] if "data" in p]
    assert "https://***@hooks.example.com/x" in data[0]["prompt"]
    assert data[0]["valueSchema"]["title"] == data[0]["prompt"]
    reply = done.json()["result"]["task"]["status"]["message"]["parts"][0]["text"]
    assert reply.endswith(" via https://***@hooks.example.com/x.")
    assert leaked(sent.text, got.text, done.text) == []
