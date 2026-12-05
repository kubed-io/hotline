"""The skeleton's surface: what is served, and with which inputs.

These pin the interfaces the rest of Epic 1 fills in. A blank raises
``NotImplementedError`` naming its spec rows and its issue; the test for a blank is
replaced by the behaviour's own tests when its issue lands.
"""

from __future__ import annotations

import pathlib
import re

import pytest
from kubed.mcp.bus import Bus
from kubed.mcp.store import Store

from kubed.hotline.a2a import wire
from kubed.hotline.a2a.service import A2A, METHODS, UNSUPPORTED
from kubed.hotline.backends import BackendRegistry
from kubed.hotline.caller import Caller, caller_of
from kubed.hotline.hub import Directory, Hub, TaskRecords, Turns
from kubed.hotline.names import package_version
from kubed.hotline.upstream.routes import declared
from kubed.hotline.views import AgentList, TaskView

pytestmark = pytest.mark.unit

PACKAGE = pathlib.Path(__file__).resolve().parent.parent / "kubed" / "hotline"


async def _tools(mcp) -> dict:
    return {tool.name: tool for tool in await mcp.server.list_tools()}


async def test_three_tools_are_served(mcp) -> None:
    assert sorted(await _tools(mcp)) == ["get_task", "list_agents", "send_message"]


@pytest.mark.parametrize(
    ("tool", "properties", "required"),
    [
        ("list_agents", {"status", "kind"}, set()),
        (
            "send_message",
            {
                "to",
                "message",
                "context_id",
                "task_id",
                "decision",
                "input_id",
                "wait_seconds",
            },
            {"to"},
        ),
        ("get_task", {"task_id", "wait_seconds", "cancel"}, {"task_id"}),
    ],
)
async def test_a_tools_inputs_are_exactly_the_specs(
    mcp, tool: str, properties: set[str], required: set[str]
) -> None:
    schema = (await _tools(mcp))[tool].parameters
    assert set(schema["properties"]) == properties
    assert set(schema.get("required", ())) == required
    assert schema["additionalProperties"] is False, "an unknown argument is refused"
    assert all("description" in p for p in schema["properties"].values())


async def test_no_tool_takes_the_caller_as_an_argument(mcp) -> None:
    """The caller is the request's (MCP-2), never something a model can write."""
    for tool in (await _tools(mcp)).values():
        assert not {"agent", "caller", "from"} & set(tool.parameters["properties"])


async def test_the_tools_annotations_are_mcp_6s(mcp) -> None:
    hints = {
        name: (
            tool.annotations.read_only_hint,
            tool.annotations.destructive_hint,
            tool.annotations.idempotent_hint,
            tool.annotations.open_world_hint,
        )
        for name, tool in (await _tools(mcp)).items()
    }
    assert hints == {
        "list_agents": (True, False, True, False),
        "send_message": (False, False, False, True),
        "get_task": (False, False, True, False),
    }


async def test_a_tools_output_schema_is_its_view(mcp) -> None:
    tools = await _tools(mcp)
    assert set(tools["list_agents"].output_schema["properties"]) == set(
        AgentList.model_fields
    )
    for name in ("send_message", "get_task"):
        assert set(tools[name].output_schema["properties"]) == set(
            TaskView.model_fields
        )


async def test_the_resource_templates(mcp) -> None:
    templates = await mcp.server.list_resource_templates()
    assert sorted(str(t.uri_template) for t in templates) == [
        "agent://{name}",
        "task://{task_id}",
    ]


async def test_every_route_is_declared_with_its_models(mcp) -> None:
    routes = {(r.method, r.path): r for r in declared(mcp)}
    assert set(routes) == {
        ("GET", "/agents"),
        ("GET", "/.well-known/agent-card.json"),
        ("GET", "/agents/{name}/.well-known/agent-card.json"),
        ("POST", "/a2a"),
        ("POST", "/agents/{name}/a2a"),
    }
    assert all(r.response is not None for r in routes.values())
    for path in ("/a2a", "/agents/{name}/a2a"):
        rpc = routes[("POST", path)]
        assert (rpc.body, rpc.response) == (wire.JsonRpcRequest, wire.JsonRpcResponse)
        assert {p.name for p in rpc.parameters} == {"A2A-Version", "Hotline-Agent"}
    assert routes[("GET", "/agents")].response is AgentList


async def test_a2a_off_serves_no_a2a_route() -> None:
    from kubed.hotline.main import create_app

    off = create_app({"a2a": {"enabled": False}})
    assert {r.path for r in declared(off)} == {"/agents"}


def test_the_a2a_methods_are_1_0s_and_each_has_a_handler() -> None:
    assert set(METHODS) == {
        "SendMessage",
        "SendStreamingMessage",
        "GetTask",
        "ListTasks",
        "CancelTask",
        "SubscribeToTask",
    }
    assert not set(METHODS) & UNSUPPORTED
    for method in METHODS.values():
        assert callable(getattr(A2A, method.handler))
    assert {n for n, m in METHODS.items() if m.streams} == {
        "SendStreamingMessage",
        "SubscribeToTask",
    }


def test_a2a_wire_models_write_camel_case() -> None:
    task = wire.Task(
        id="tsk_1",
        context_id="ctx_1",
        status=wire.TaskStatus(state="TASK_STATE_CANCELED"),
    )
    assert task.model_dump(by_alias=True, exclude_none=True) == {
        "id": "tsk_1",
        "contextId": "ctx_1",
        "status": {"state": "TASK_STATE_CANCELED"},
    }
    sent = wire.SendMessageRequest.model_validate(
        {
            "message": {
                "messageId": "m1",
                "role": "ROLE_USER",
                "parts": [{"text": "hi"}],
            },
            "configuration": {"returnImmediately": True},
        }
    )
    assert sent.configuration.return_immediately is True


async def test_everything_the_container_builds_resolves(mcp) -> None:
    """The whole graph, with nothing passed by hand."""
    for key in (Store, Bus, BackendRegistry, TaskRecords, Turns, Directory, Hub, A2A):
        assert isinstance(await mcp.resolve(key), key)
    records = await mcp.resolve(TaskRecords)
    assert records._store is await mcp.resolve(Store)
    assert records._bus is await mcp.resolve(Bus)


async def test_health_reports_what_each_component_reports(http) -> None:
    body = (await http.get("/health")).json()
    assert (body["status"], body["name"], body["version"]) == (
        "ok",
        "hotline",
        package_version(),
    )
    assert body["components"]["agents"] == {
        "assistant": {"kind": "openai_responses", "status": "online"},
        "reviewer": {"kind": "openai_responses", "status": "offline"},
    }
    assert body["components"]["a2a"] == {"enabled": True}
    assert "store" in body["components"], "kubed-mcp's own report"


async def test_health_keys_each_agent_by_its_address() -> None:
    """Two agents named alike in two namespaces are two reports (MAIL-2)."""
    import httpx2

    from kubed.hotline.main import create_app

    backend = {
        "name": "main",
        "kind": "openai_responses",
        "url": "http://agents.example.com/{namespace}/{name}/responses",
    }
    app = create_app(
        {
            "backends": [backend],
            "agents": [
                {"name": "a", "description": "A.", "backend": "main"},
                {
                    "name": "a",
                    "namespace": "ops",
                    "description": "A.",
                    "backend": "main",
                    "enabled": False,
                },
            ],
        }
    )
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        body = (await c.get("/health")).json()
    assert body["components"]["agents"] == {
        "a": {"kind": "openai_responses", "status": "online"},
        "ops/a": {"kind": "openai_responses", "status": "offline"},
    }


async def test_a_blank_route_answers_501_naming_its_issue(http) -> None:
    answer = await http.post("/agents/assistant/a2a", json={})
    assert answer.status_code == 501
    assert "kubed-io/hotline#7" in answer.json()["detail"]


async def test_a_blank_tool_fails_naming_its_issue(mcp) -> None:
    """``get_task`` on a task that exists reaches ``TaskView.of``, a blank."""
    from kubed.mcp import ToolError

    from kubed.hotline.domain import SendRequest

    hub = await mcp.resolve(Hub)
    accepted = await hub.accept(
        caller_of().agent, SendRequest(to="assistant", message="hi")
    )
    with pytest.raises(ToolError, match="MCP-11, DOM-10: kubed-io/hotline#6"):
        await mcp.server.call_tool("get_task", {"task_id": accepted.record.task_id})


async def test_get_task_refuses_a_task_it_cant_find(mcp) -> None:
    from kubed.mcp import ToolError

    with pytest.raises(ToolError, match=r"^Task 'tsk_1' not found\.$"):
        await mcp.server.call_tool("get_task", {"task_id": "tsk_1"})


def test_the_caller_defaults_off_http() -> None:
    from kubed.hotline.caller import caller_of

    assert caller_of() == Caller(agent="anonymous", tasks="auto", tools="directory")


def test_every_blank_names_its_rows_and_its_issue() -> None:
    """``grep -rn NotImplementedError kubed/`` is the list of what is left."""
    blank = re.compile(r"raise NotImplementedError\((.*)")
    named = re.compile(r"[A-Z0-9]{2,4}-\d+.*(_ISSUE|kubed-io/(hotline|quick-mcp)#\d+)")
    unnamed = [
        f"{path.relative_to(PACKAGE)}:{number}"
        for path in PACKAGE.rglob("*.py")
        if "upstream" not in path.parts
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if (found := blank.search(line)) and not named.search(found.group(1))
    ]
    assert not unnamed, f"a blank must name its spec rows and its issue: {unnamed}"
