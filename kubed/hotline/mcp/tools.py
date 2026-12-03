"""The three tools. Each is its arguments, a call on the hub, and a view of the
answer: no rule lives here.

A tool has no identity argument: the caller is ``Inject[Caller]`` (MCP-2). The input
schema is the function's own parameters, so a description or a bound changed here
changes ``tools/list``, the wiki's Tools page and nothing else.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Annotated, Literal

from kubed.mcp import Context, Inject, ToolError
from kubed.mcp.protocol import ToolAnnotations
from pydantic import Field

from ..caller import Caller
from ..domain import Decision, HotlineError, SendRequest
from ..hub import Hub
from ..views import AgentList, AgentView, TaskView

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

# MCP-6. A tool is registered under its function's name.
ANNOTATIONS: dict[str, ToolAnnotations] = {
    "list_agents": ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
    "send_message": ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=True,
    ),
    "get_task": ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
}


@contextmanager
def refusals() -> Iterator[None]:
    """A hub refusal, as the tool error whose text the caller reads (MCP-9)."""
    try:
        yield
    except HotlineError as refused:
        raise ToolError(str(refused)) from None


async def list_agents(
    hub: Inject[Hub],
    status: Annotated[
        Literal["online", "busy", "offline", "all"],
        Field(description="Which agents to list, by status."),
    ] = "online",
    kind: Annotated[
        str | None,
        Field(description="Only agents of this kind, such as openai_responses."),
    ] = None,
) -> AgentList:
    """List the agents you can send a message to, each with its name, what it is for
    and whether it is online. Pass a name as `to` in send_message."""
    with refusals():
        cards = await hub.directory.cards(status=status, kind=kind)
    return AgentList(agents=[AgentView.of(card) for card in cards])


async def send_message(
    hub: Inject[Hub],
    caller: Inject[Caller],
    ctx: Context,
    to: Annotated[str, Field(description="The agent's name, from list_agents.")],
    message: Annotated[
        str | None,
        Field(
            description="The text to send. Required unless decision is given; with "
            "a decision, the reason given to the agent."
        ),
    ] = None,
    context_id: Annotated[
        str | None,
        Field(
            description="Continue this conversation: the context_id an earlier reply "
            "from the same agent returned. Omit to start a new one."
        ),
    ] = None,
    task_id: Annotated[
        str | None,
        Field(description="The task a decision answers. Only with decision."),
    ] = None,
    decision: Annotated[
        Decision | None,
        Field(description="Answer a task that is waiting for approval."),
    ] = None,
    input_id: Annotated[
        str | None,
        Field(
            description="Which pending input the decision answers. Needed only when "
            "the task has more than one."
        ),
    ] = None,
    wait_seconds: Annotated[
        float | None,
        Field(
            ge=0,
            description="How long to wait for the reply before returning a task "
            "that is still working. Defaults to the server's.",
        ),
    ] = None,
) -> TaskView:
    """Send a message to an agent and get its reply, or answer an approval it asked
    for. A reply that takes longer than the wait comes back as a task still working:
    poll it with get_task. A state of input_required lists pending_inputs to answer
    with another send_message carrying task_id and decision."""
    request = SendRequest(
        to=to,
        message=message,
        context_id=context_id,
        task_id=task_id,
        decision=decision,
        input_id=input_id,
    )
    # TODO(kubed-io/hotline#6): MCP-12, path A. Running as an MCP task, this is
    # hub.accept(..., task_id=<the carried id>) then hub.run_turn(...), inline.
    # MCP-14, both paths run under kubed-mcp's heartbeat(ctx, every=5, ...).
    with refusals():
        record = await hub.send(caller.agent, request, wait=wait_seconds)
    return TaskView.of(record)


async def get_task(
    hub: Inject[Hub],
    caller: Inject[Caller],
    ctx: Context,
    task_id: Annotated[str, Field(description="The task_id send_message returned.")],
    wait_seconds: Annotated[
        float,
        Field(ge=0, description="Wait up to this long for the task to change."),
    ] = 0,
    cancel: Annotated[
        bool, Field(description="Cancel the task, then return it.")
    ] = False,
) -> TaskView:
    """Read a task send_message left working, optionally waiting for it to change,
    or cancel it."""
    with refusals():
        if cancel:
            record = await hub.cancel(caller.agent, task_id)
        elif wait_seconds:
            record = await hub.wait(
                caller.agent, task_id, timeout=hub.clamp_wait(wait_seconds)
            )
        else:
            record = await hub.get(caller.agent, task_id)
    return TaskView.of(record)


TOOLS = (list_agents, send_message, get_task)


def register(mcp: QuickMCP) -> None:
    for tool in TOOLS:
        mcp.tool(tool, annotations=ANNOTATIONS[tool.__name__])
    # TODO(kubed-io/hotline#6): MCP-12, send_message is declared
    # task=TaskConfig(mode="optional", poll_interval=hub.poll_interval) once the
    # tasks component is in main's components (kubed-io/quick-mcp#111). FastMCP
    # refuses to start a task tool without it.
