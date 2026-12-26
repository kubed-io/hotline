"""The ``agents`` mode: one tool per selected agent, a copy of ``send_message`` with
``to`` bound (MCP-4, MCP-25 to MCP-27), and the selection's refusals (MCP-23).

Most of these serve the app over in-process HTTP, as ``tests/test_visibility.py``
does: a header and a query are a live request's.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import QuickMCP, ToolError
from kubed.mcp.protocol import INVALID_PARAMS, MCPError, types

from kubed.hotline.backends import TurnResult
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    AgentCard,
    AgentSkill,
    Registration,
    Selection,
    TaskQuery,
    TaskState,
)
from kubed.hotline.hub import Hub, Members, Turns
from kubed.hotline.main import create_app
from kubed.hotline.mcp.agent_tools import agent_tool, describe
from tests.conftest import BACKENDS
from tests.fakes import CALLER, Scripted, agent_tools, completed, naming, pending

pytestmark = pytest.mark.unit

ENDS = 5.0
TESTER = f"default/{CALLER}"  # every client's caller (``tests.fakes.naming``)
SKILLS = [
    {"id": "review", "name": "Review", "description": "Reviews a change."},
    {"id": "test", "name": "Test", "description": "Tests a change."},
]
AGENTS: list[dict[str, Any]] = [
    {
        "name": "a",
        "title": "Agent A",
        "description": "Reviews and tests changes.",
        "backend": "main",
        "skills": SKILLS,
    },
    {"name": "b", "namespace": "ns", "description": "Agent B.", "backend": "main"},
    {"name": "c", "namespace": "ns", "description": "Agent C.", "backend": "main"},
]
SELECTED = {"Hotline-Tools": "agents", "Hotline-Agents": "a, ns/b"}
EVERY = ["cancel_task", "join", "leave", "send_message"]
BAD = (
    "Hotline-Agents item 1 'Bad' must be [alias=]name, [alias=]namespace/name "
    "or a glob, joined with ';'."
)
CONFLICT = "Hotline-Agents item 2 's=a' names 'a' again as 's'; it is 'r' already."
SENDS_A = (
    "Sends a message to a through Hotline; pass context_id to continue a conversation."
)


@pytest.fixture
def scripted() -> Scripted:
    return Scripted([])


@pytest.fixture
def app(scripted: Scripted) -> QuickMCP:
    """Three agents, ``scripted`` answering for each."""
    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app = create_app({"backends": BACKENDS, "agents": AGENTS})
    app.override(OpenAIResponsesBackend, scripted)
    return app


@pytest.fixture
def queued(monkeypatch) -> list[tuple[str, int]]:
    """Every turn queued on Docket (path B), run as it would be."""
    seen: list[tuple[str, int]] = []
    real = Turns.enqueue

    async def enqueue(self: Turns, tenant: str, task_id: str, number: int) -> str:
        seen.append((task_id, number))
        return await real(self, tenant, task_id, number)

    monkeypatch.setattr(Turns, "enqueue", enqueue)
    return seen


@asynccontextmanager
async def over_http(
    app: QuickMCP,
    headers: dict[str, str | None] | None = None,
    *,
    url: str = "http://test/mcp",
    **options: Any,
) -> AsyncIterator[Client]:
    """A client of ``app`` at ``url`` over in-process HTTP, sending ``headers``, named
    ``tester`` unless they say otherwise (``tests.fakes.naming``), with the lifespan
    and a real Docket."""
    asgi = app.server.http_app()

    def factory(**kwargs: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=asgi), **kwargs)

    transport = StreamableHttpTransport(
        url, headers=naming(headers, url), httpx_client_factory=factory
    )
    async with asgi.router.lifespan_context(asgi), Client(transport, **options) as c:
        yield c


def card(**fields: Any) -> AgentCard:
    return AgentCard(
        **{
            "namespace": "x",
            "name": "a",
            "title": "A",
            "description": "Does things.",
            "kind": "openai_responses",
            "status": "online",
            "skills": [],
            **fields,
        }
    )


# describe and agent_tool (MCP-25, MCP-26).


def test_describe() -> None:
    skills = [AgentSkill(**skill) for skill in SKILLS]
    assert describe(card(skills=skills)) == (
        "Does things.\n"
        "Skills: Review, Test.\n"
        "Sends a message to x/a through Hotline; pass context_id to continue a "
        "conversation."
    )
    default = [AgentSkill(id="default", name="A", description="Does things.")]
    assert describe(card(namespace="default", skills=default)) == (
        f"Does things.\n{SENDS_A}"
    )


def test_a_members_tool_names_no_skill() -> None:
    """A member's ``mail`` skill says nothing a tool does not (MCP-26)."""
    member = card(
        namespace="ops",
        name="x",
        kind="member",
        description="A live session.",
        skills=[AgentSkill(id="mail", name="x", description="A live session.")],
    )
    text = describe(member)
    assert "Skills:" not in text
    assert text.endswith(
        "Sends a message to ops/x through Hotline; pass context_id to continue a conversation."
    )


def test_describe_cuts_the_description_first() -> None:
    skills = [AgentSkill(**skill) for skill in SKILLS]
    text = describe(card(namespace="default", description="d" * 2000, skills=skills))
    described, listed, sends = text.split("\n")
    assert len(text) == 1024
    assert described.endswith("d…")
    assert (listed, sends) == ("Skills: Review, Test.", SENDS_A)
    # Lines that alone pass the limit: the whole text is cut.
    many = [AgentSkill(id=f"s{i}", name="s" * 50, description="") for i in range(30)]
    cut = describe(card(skills=many))
    assert len(cut) == 1024
    assert cut.startswith("Does things.\nSkills: ")
    assert cut.endswith("…")


async def test_an_agent_tool_is_send_message_without_to(app) -> None:
    send = await app.get_tool("send_message")
    hub = await app.resolve(Hub)
    chosen = (await hub.directory.select(DEFAULT_TENANT, Selection.parse("a")))[0]
    tool = agent_tool(send, chosen)
    assert (tool.name, tool.title) == ("a", "Agent A")
    assert tool.description == describe(chosen.card)
    assert "to" not in tool.parameters["properties"]
    assert "to" not in tool.parameters.get("required", [])
    others = {k: v for k, v in send.parameters["properties"].items() if k != "to"}
    assert tool.parameters["properties"] == others
    assert tool.annotations == send.annotations
    assert tool.output_schema == send.output_schema
    assert tool.task_config == send.task_config
    # The registered tool keeps its own.
    assert "to" in (await app.get_tool("send_message")).parameters["properties"]
    assert (await app.get_tool("send_message")).parameters["required"] == ["to"]


# tools/list in the agents mode (MCP-4, MCP-25).


async def test_agents_mode_lists_the_selected_tools(app) -> None:
    async with over_http(app, SELECTED, mode="legacy") as client:
        tools = {tool.name: tool for tool in agent_tools(await client.list_tools())}
    # A client without tasks is listed cancel_task too (MCP-4).
    assert sorted(tools) == ["a", "b", "cancel_task"]
    for name in ("a", "b"):
        assert tools[name].execution.task_support == "optional"
        assert "to" not in tools[name].input_schema["properties"]
    assert tools["a"].title == "Agent A"
    assert tools["a"].description == (
        "Reviews and tests changes.\nSkills: Review, Test.\n" + SENDS_A
    )
    assert tools["b"].description.endswith(
        "Sends a message to ns/b through Hotline; pass context_id to continue a "
        "conversation."
    )


async def test_repeated_query_selections_are_or_when_served(app) -> None:
    """MCP-1, MCP-23: two ``agents=`` parameters, a comma in the second, select as
    one list."""
    url = "http://test/mcp?tools=agents&agents=a&agents=ns/b,ns/c"
    async with over_http(app, url=url) as client:
        names = sorted(tool.name for tool in agent_tools(await client.list_tools()))
    assert names == ["a", "b", "c"]


async def test_a_selection_lists_members_as_tools(app) -> None:
    """MCP-23, MCP-25: a glob reaches a member; no selection does not."""
    await (await app.resolve(Members)).register(
        DEFAULT_TENANT, Registration(namespace="ops", name="x")
    )
    for agents, listed in (
        ("ops/*", ["x"]),
        ("*/*", ["a", "b", "c", "x"]),
        (None, ["a", "b", "c"]),
    ):
        headers = {"Hotline-Tools": "agents"}
        if agents:
            headers["Hotline-Agents"] = agents
        async with over_http(app, headers) as client:
            tools = {tool.name: tool for tool in agent_tools(await client.list_tools())}
        assert sorted(tools) == listed
    assert tools["a"].description.endswith("conversation.")
    headers = {"Hotline-Tools": "agents", "Hotline-Agents": "ops/*"}
    async with over_http(app, headers) as client:
        (member,) = agent_tools(await client.list_tools())
    assert "Skills:" not in member.description
    assert member.description == (
        "A live session.\nSends a message to ops/x through Hotline; pass "
        "context_id to continue a conversation."
    )


async def test_a_send_to_a_member_outside_the_selection_is_a_ghost(
    app, scripted
) -> None:
    members = await app.resolve(Members)
    for name in ("x", "cluster-15"):
        await members.register(
            DEFAULT_TENANT,
            Registration(namespace="cluster" if "-" in name else "ops", name=name),
        )
    headers = {"Hotline-Agents": "*/cluster-*"}
    async with over_http(app, headers) as client:
        texts = []
        for to in ("ops/x", "ops/ghost"):
            with pytest.raises(ToolError) as refused:
                await client.call_tool("send_message", {"to": to, "message": "hi"})
            texts.append(str(refused.value).replace(to, "<to>"))
        # A selected member takes the mail.
        sent = await client.call_tool(
            "send_message", {"to": "cluster/cluster-15", "message": "hi"}
        )
    assert texts[0] == texts[1]
    assert texts[0].endswith(
        "selection: cluster/cluster-15. Read a2a://agents/_index.md to inspect."
    )
    assert not sent.is_error
    assert scripted.sent == []


async def test_a2a_agents_under_a_selection_shows_members(app) -> None:
    import json

    await (await app.resolve(Members)).register(
        DEFAULT_TENANT, Registration(namespace="ops", name="x")
    )
    async with over_http(app, {"Hotline-Agents": "ops/*"}) as client:
        result = await client.read_resource("a2a://agents/_index.json")
    assert [row["name"] for row in json.loads(result[0].text)] == ["ops/x"]


async def test_agents_mode_lists_the_same_to_a_tasks_client(app) -> None:
    async with over_http(app, SELECTED) as client:
        assert [tool.name for tool in agent_tools(await client.list_tools())] == [
            "a",
            "b",
        ]


async def test_agents_mode_with_every_agent_lists_each(app) -> None:
    """No selection: every configured agent; two named ``b`` or ``c`` in one namespace
    need nothing more."""
    async with over_http(app, {"Hotline-Tools": "agents"}, mode="legacy") as client:
        names = [tool.name for tool in agent_tools(await client.list_tools())]
    assert names == ["a", "b", "c", "cancel_task"]


async def test_directory_and_off_are_unchanged(app) -> None:
    async with over_http(app, mode="legacy") as client:
        directory = sorted(tool.name for tool in await client.list_tools())
    async with over_http(app, {"Hotline-Agents": "a"}, mode="legacy") as client:
        scoped = sorted(tool.name for tool in await client.list_tools())
    async with over_http(app, {"Hotline-Tools": "off"}) as client:
        off = await client.list_tools()
    async with over_http(app) as client:
        tasks_client = sorted(tool.name for tool in await client.list_tools())
    assert directory == scoped == EVERY
    assert off == []
    assert tasks_client == ["join", "leave", "send_message"]


# tools/call of an agent tool (MCP-4, MCP-27).


async def test_a_call_runs_as_send_message(app, scripted, queued) -> None:
    scripted.results = [completed("hi back")]
    async with over_http(app, SELECTED, mode="legacy") as client:
        result = await asyncio.wait_for(client.call_tool("a", {"message": "hi"}), ENDS)
    out = result.structured_content
    assert (out["agent"], out["state"], out["message"]) == ("a", "completed", "hi back")
    assert out["status_message"] is None
    assert "backend_state" not in out
    assert scripted.sent == ["hi"]
    # Path B: queued on Docket, as a plain send_message is.
    assert queued == [(out["task_id"], 1)]
    hub = await app.resolve(Hub)
    assert (await hub.get(DEFAULT_TENANT, TESTER, out["task_id"])).agent == "default/a"


async def test_an_agent_tool_takes_no_to(app, scripted, queued) -> None:
    """Review Focus 2: refused, never re-targeted at the agent ``to`` names."""
    async with over_http(app, SELECTED) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("a", {"to": "b", "message": "hi"})
    assert str(refused.value) == "a sends only to its own agent; it takes no 'to'."
    assert scripted.sent == []
    assert queued == []
    hub = await app.resolve(Hub)
    for agent in ("a", "ns/b"):
        assert (
            await hub.list_tasks(DEFAULT_TENANT, TESTER, TaskQuery(agent=agent))
        ).tasks == []


async def test_a_stale_agent_tool_is_unknown(app, scripted) -> None:
    """MCP-27: a tool the session no longer lists names the selection."""
    headers = {"Hotline-Tools": "agents", "Hotline-Agents": "a"}
    async with over_http(app, headers) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("b", {"message": "hi"})
    assert str(refused.value) == (
        "Unknown agent 'b'. Available agents in this session's Hotline-Agents "
        "selection: a. Read a2a://agents/_index.md to inspect."
    )
    assert scripted.sent == []


async def test_an_agent_tool_is_callable_in_every_mode(app, scripted, queued) -> None:
    """A mode changes what is listed, never what can be called (MCP-4)."""
    scripted.results = [completed("one"), completed("two")]
    async with over_http(app, mode="legacy") as client:
        directory = await asyncio.wait_for(
            client.call_tool("a", {"message": "hi"}), ENDS
        )
        with pytest.raises(ToolError) as unknown:
            await client.call_tool("nobody", {"message": "hi"})
    off = {"Hotline-Tools": "off", "Hotline-Agents": "ns/*"}
    async with over_http(app, off, mode="legacy") as client:
        hidden = await asyncio.wait_for(client.call_tool("b", {"message": "hi"}), ENDS)
    assert directory.structured_content["message"] == "one"
    assert (
        hidden.structured_content["agent"],
        hidden.structured_content["message"],
    ) == (
        "ns/b",
        "two",
    )
    assert str(unknown.value) == "Unknown tool: 'nobody'"


async def test_a_send_message_call_is_left_alone(app, scripted, queued) -> None:
    """A registered name is never rewritten, in the agents mode too."""
    scripted.results = [completed("hi back")]
    async with over_http(app, SELECTED, mode="legacy") as client:
        result = await asyncio.wait_for(
            client.call_tool("send_message", {"to": "ns/b", "message": "hi"}), ENDS
        )
    assert (result.structured_content["agent"], scripted.sent) == ("ns/b", ["hi"])


async def test_a_tasks_client_gets_a_create_task_result(app, scripted) -> None:
    """MCP-27: the renamed call is ``send_message``'s, its task setting included."""
    scripted.results = [completed("hi back")]
    async with over_http(app, SELECTED) as client:
        task = await call_tool_task(client, "a", {"message": "hi"})
        result = await asyncio.wait_for(task.result(), ENDS)
    assert task.task_id
    out = result.structured_content
    assert (out["agent"], out["state"], out["message"]) == ("a", "completed", "hi back")


async def test_the_query_form_survives_path_a(app, scripted) -> None:
    """Review Focus 3, kagent's URL: the worker keeps the mode, the selection and the
    caller, so the agent tool reaches its agent as its caller. The selection is an
    alias, ``r=a``: only the carried selection names ``r``. At the input the leg
    parks with its form (MCP-15)."""
    scripted.results = [
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("in_1"))
    ]
    url = "http://test/mcp?tools=agents&agents=r%3Da&agent=foo"
    async with over_http(app, url=url) as client:
        names = [tool.name for tool in agent_tools(await client.list_tools())]
        task = await call_tool_task(client, "r", {"message": "deploy"})
        status = await task.wait(state="input_required", timeout=ENDS)
        hub = await app.resolve(Hub)
        page = await hub.list_tasks(DEFAULT_TENANT, "default/foo", TaskQuery(agent="a"))
        [mine] = page.tasks
    [form] = status.input_requests.values()
    assert names == ["r"]
    assert form["params"]["message"] == (
        f"a asks: {mine.pending_inputs[0].prompt}. (task {mine.task_id})"
    )
    assert mine.caller == "default/foo"
    assert mine.agent == "default/a"


async def test_a_task_read_names_the_agent_tool_in_its_approval(app, scripted) -> None:
    """MCP-11, MCP-18: a read approval says the same as the message: ``r(...)`` in
    the agents mode, where ``send_message`` isn't listed; ``send_message`` otherwise."""
    import json

    async def read(client: Client, task_id: str) -> dict[str, Any]:
        got = await client.read_resource(f"a2a://tasks/{task_id}")
        return json.loads(got[0].text)

    scripted.results = [
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("in_1")),
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("in_1")),
    ]
    agents = {"Hotline-Tools": "agents", "Hotline-Agents": "r=a"}
    async with over_http(app, agents, mode="legacy") as client:
        sent = await client.call_tool("r", {"message": "deploy"})
        task_id = sent.structured_content["task_id"]
        polled = await read(client, task_id)
    assert polled["status_message"] == (
        f"Waiting for input: call r(task_id='{task_id}', "
        "inputs={'in_1': true|false}); a reply without inputs accepts them all."
    )
    async with over_http(app, mode="legacy") as client:
        sent = await client.call_tool("send_message", {"to": "a", "message": "x"})
        task_id = sent.structured_content["task_id"]
        polled = await read(client, task_id)
    assert polled["status_message"] == (
        f"Waiting for input: call send_message(to='a', task_id='{task_id}', "
        "inputs={'in_1': true|false}); a reply without inputs accepts them all."
    )


# The selection's refusals (MCP-23).


@pytest.mark.parametrize(("value", "text"), [("Bad", BAD), ("r=a, s=a", CONFLICT)])
@pytest.mark.parametrize("mode", ["directory", "agents", "off"])
async def test_a_bad_selection_is_invalid_params(
    app, scripted, mode: str, value: str, text: str
) -> None:
    """In every mode, on a listing, any call and an ``a2a://tasks/`` read: never a tool
    error from inside ``send_message``."""
    headers = {"Hotline-Tools": mode, "Hotline-Agents": value}
    async with over_http(app, headers) as client:
        with pytest.raises(MCPError) as listing:
            await client.list_tools()
        with pytest.raises(MCPError) as sent:
            await client.call_tool("send_message", {"to": "a", "message": "hi"})
        with pytest.raises(MCPError) as named:
            await client.call_tool("a", {"message": "hi"})
        with pytest.raises(MCPError) as read:
            await client.read_resource("a2a://tasks/tsk_1")
    for refused in (listing, sent, named, read):
        assert (refused.value.error.code, refused.value.error.message) == (
            INVALID_PARAMS,
            text,
        )
    assert scripted.sent == []


async def test_no_list_changed_is_sent(app, scripted) -> None:
    """Ruling 1, as Task 1's finding 4 leaves it: the listing is the session's, fixed
    for its life, so Hotline never notifies a change. FastMCP's declaration is pinned
    by ``test_fastmcp_declares_tools_list_changed``."""
    seen: list[Any] = []

    async def handler(message: Any) -> None:
        seen.append(message)

    scripted.results = [completed("hi back")]
    async with over_http(app, SELECTED, message_handler=handler) as client:
        first = [tool.name for tool in agent_tools(await client.list_tools())]
        task = await call_tool_task(client, "a", {"message": "hi"})
        await asyncio.wait_for(task.result(), ENDS)
        again = [tool.name for tool in agent_tools(await client.list_tools())]
        await asyncio.sleep(0.05)
    assert first == again == ["a", "b"]
    assert not [m for m in seen if isinstance(m, types.ToolListChangedNotification)]
