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
from kubed.hotline.a2a.service import A2A, METHODS, NO_PUSH, UNSUPPORTED
from kubed.hotline.backends import BackendRegistry
from kubed.hotline.caller import Caller
from kubed.hotline.domain import DEFAULT_TENANT
from kubed.hotline.hub import Directory, Hub, TaskRecords, Turns
from kubed.hotline.main import create_app
from kubed.hotline.mcp.membership import MembershipView
from kubed.hotline.names import package_version
from kubed.hotline.views import TaskView

pytestmark = pytest.mark.unit

PACKAGE = pathlib.Path(__file__).resolve().parent.parent / "kubed" / "hotline"


async def _tools(mcp) -> dict:
    return {tool.name: tool for tool in await mcp.server.list_tools()}


async def test_the_tools_are_served(mcp) -> None:
    assert sorted(await _tools(mcp)) == ["cancel_task", "join", "leave", "send_message"]


@pytest.mark.parametrize(
    ("tool", "properties", "required"),
    [
        (
            "send_message",
            {
                "to",
                "message",
                "context_id",
                "task_id",
                "inputs",
                "wait_seconds",
            },
            {"to"},
        ),
        ("cancel_task", {"task_id"}, {"task_id"}),
        (
            "join",
            {"namespace", "member_id", "name", "title", "accepts"},
            {"namespace", "member_id"},
        ),
        ("leave", {"member_id"}, {"member_id"}),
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
        "send_message": (False, False, False, True),
        "cancel_task": (False, True, True, True),
        "join": (False, False, True, False),
        "leave": (False, False, True, False),
    }


async def test_a_tools_output_schema_is_its_view(mcp) -> None:
    tools = await _tools(mcp)
    for name in ("send_message", "cancel_task"):
        assert set(tools[name].output_schema["properties"]) == set(
            TaskView.model_fields
        )
    for membership in ("join", "leave"):
        assert set(tools[membership].output_schema["properties"]) == set(
            MembershipView.model_fields
        )


async def _templates(app) -> list[str]:
    return sorted(
        str(t.uri_template) for t in await app.server.list_resource_templates()
    )


async def test_the_resource_templates(mcp) -> None:
    """The card's template is declared with A2A off too: its read misses then."""
    templates = [
        "a2a://agents/{namespace}/{name}",
        "a2a://inbox/next{?wait}",
        "a2a://inbox/{message_id}",
        "a2a://tasks/{task_id}{?wait}",
    ]
    assert await _templates(mcp) == templates
    off = create_app({"a2a": {"enabled": False}})
    assert await _templates(off) == templates


async def test_the_resources(mcp) -> None:
    """The folders are listed by their own address; their items by template."""
    listed = sorted(str(r.uri) for r in await mcp.server.list_resources())
    assert listed == [
        "a2a://agents",
        "a2a://inbox",
        "a2a://inbox/next",
        "skill://hotline/hotline/SKILL.md",
    ]


def test_the_a2a_methods_are_1_0s_and_each_has_a_handler() -> None:
    assert set(METHODS) == {
        "SendMessage",
        "SendStreamingMessage",
        "GetTask",
        "ListTasks",
        "CancelTask",
        "SubscribeToTask",
    }
    assert not set(METHODS) & (NO_PUSH | UNSUPPORTED)
    assert not NO_PUSH & UNSUPPORTED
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


async def test_health_reports_the_store_engine(http) -> None:
    """With no ``store`` section the engine is memory, and ``/health`` says so: what
    an operator checks for a replica wrongly run on it (STA-15, HTTP-1)."""
    body = (await http.get("/health")).json()
    assert body["components"]["store"] == {"engine": "memory", "prefix": "hotline"}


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


async def test_a_cancel_refuses_a_task_it_cant_find(mcp) -> None:
    from kubed.mcp import ToolError

    with pytest.raises(ToolError, match=r"^Task 'tsk_1' not found\.$"):
        await mcp.server.call_tool("cancel_task", {"task_id": "tsk_1"})


def test_the_caller_defaults_off_http() -> None:
    from kubed.hotline.caller import caller_of

    assert caller_of() == Caller(
        agent="anonymous", tasks="auto", tools="directory", tenant=DEFAULT_TENANT
    )


def test_every_blank_names_its_rows_and_its_issue() -> None:
    """``grep -rn NotImplementedError kubed/`` is the list of what is left."""
    blank = re.compile(r"raise NotImplementedError\((.*)")
    named = re.compile(r"[A-Z0-9]{2,4}-\d+.*(_ISSUE|kubed-io/(hotline|quick-mcp)#\d+)")
    unnamed = [
        f"{path.relative_to(PACKAGE)}:{number}"
        for path in PACKAGE.rglob("*.py")
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if (found := blank.search(line)) and not named.search(found.group(1))
    ]
    assert not unnamed, f"a blank must name its spec rows and its issue: {unnamed}"


def test_no_blank_of_issue_7_is_left() -> None:
    """#7 filled every blank that named it, directly or through its module's
    ``_ISSUE``. A later issue's blank still names its work, as the test above
    requires."""
    issue_7 = re.compile(r"kubed-io/hotline#7\b")
    left = []
    for path in PACKAGE.rglob("*.py"):
        text = path.read_text()
        named = re.search(r"^_ISSUE = \"(.*)\"$", text, re.MULTILINE)
        through_issue = named is not None and issue_7.search(named.group(1))
        left += [
            f"{path.relative_to(PACKAGE)}:{number}"
            for number, line in enumerate(text.splitlines(), 1)
            if "NotImplementedError" in line
            and (issue_7.search(line) or (through_issue and "_ISSUE" in line))
        ]
    assert left == [], f"a blank of #7 is left: {left}"
