"""The membership tools, ``join`` and ``leave`` (MBR-24, MBR-25), for a client plugin
that registers its session from its hooks.

Both are listed as any tool is, in the ``directory`` and ``agents`` modes (MCP-4): a
plugin hides them from its model, and neither the instructions nor the skill names
them (MCP-20, MCP-21). They translate only: ``Members`` decides ``member_id``'s shape,
the registration and the leave.

``member_id`` is the session's credential: no view, log or refusal holds it, and
``MembershipView`` holds no token.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal

from kubed.mcp import Inject
from kubed.mcp.protocol import ToolAnnotations
from pydantic import BaseModel, Field, ValidationError

from ..caller import Caller

# Listed beside the agent tools in the ``agents`` mode (MCP-4); no agent or member
# takes either name, so the tuple lives in ``domain``, which the config reads too.
from ..domain import MEMBER_TOOLS as MEMBER_TOOLS
from ..domain import InvalidRequest, MemberRecord, Registration, hash_token
from ..hub import Members
from . import hints
from .tools import refusals

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

# MCP-6: both change the directory, neither destroys anything, and the same call twice
# leaves it as once.
ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

MEMBER_ID = Field(
    description="The session's id, <harness>:<session id> (claude:<session_id>)."
)


class MembershipView(BaseModel):
    """Who the session is in the directory. No token: a join by the same
    ``member_id`` proves the session again."""

    namespace: str
    name: str
    address: str = Field(description="<namespace>/<name>: where others send to it.")
    member_key: str
    presence: Literal["online", "offline"]
    next: str | None = Field(
        description="The address to read the session's next message at; null once it "
        "has left."
    )


def _view(
    namespace: str,
    name: str,
    member_key: str,
    presence: Literal["online", "offline"],
    grant: str | None = None,
) -> MembershipView:
    """The view; ``next`` is ``grant``'s read address (MCP-36), written in the
    request's prefix (GW-11), or null."""
    return MembershipView(
        namespace=namespace,
        name=name,
        address=f"{namespace}/{name}",
        member_key=member_key,
        presence=presence,
        next=None if grant is None else hints.written(f"a2a://inbox/{grant}"),
    )


def _invalid(refused: ValidationError) -> InvalidRequest:
    """``Registration``'s refusal as its fixed texts: each error's field, as the
    model names it, and message, never the input (as ``POST /inbox/refuse``'s errors
    give it)."""
    fields = set(Registration.model_fields)
    parts = []
    for found in refused.errors(include_input=False, include_url=False):
        where = ".".join(str(p) for p in found["loc"] if p in fields)
        parts.append(f"{where}: {found['msg']}" if where else found["msg"])
    return InvalidRequest("; ".join(parts) or "the request is not valid")


async def join(
    members: Inject[Members],
    caller: Inject[Caller],
    namespace: Annotated[
        str, Field(description="The namespace to join, a slug: the workspace's.")
    ],
    member_id: Annotated[str, MEMBER_ID],
    name: Annotated[
        str | None,
        Field(
            description="The name to be addressed by. Omitted, one is derived from "
            "the title."
        ),
    ] = None,
    title: Annotated[str, Field(description="What the session is working on.")] = "",
    labels: Annotated[
        dict[str, str] | None,
        Field(description="Labels shown in the directory; public."),
    ] = None,
    accepts: Annotated[
        list[str] | None,
        Field(
            description="Who may send to the session: selection items such as "
            "cluster/*. Omitted, anyone may."
        ),
    ] = None,
) -> MembershipView:
    """Register this session as a member of the directory, or find it again: the same
    member_id is the same member and key; the name follows the title. For a client
    plugin's hooks."""
    with refusals():
        harness = Members.harness_of(member_id)
        try:
            reg = Registration(
                member_id=member_id,
                harness=harness,
                namespace=namespace,
                alias=name,
                title=title,
                labels=labels or {},
                accepts=None if accepts is None else ",".join(accepts),
            )
        except ValidationError as refused:
            raise _invalid(refused) from None
        joined = await members.register(caller.tenant, reg)
        # The first read address, for this join's token: an earlier join's go stale.
        grant = await members.grant(
            caller.tenant, joined.member_key, hash_token(joined.member_token)
        )
    joined_namespace, joined_name = joined.address.split("/", 1)
    return _view(joined_namespace, joined_name, joined.member_key, "online", grant)


async def leave(
    members: Inject[Members],
    caller: Inject[Caller],
    member_id: Annotated[str, MEMBER_ID],
) -> MembershipView:
    """Go offline now. The member keeps its name and still takes mail; a join by the
    same member_id brings it back. For a client plugin's hooks."""
    with refusals():
        record: MemberRecord = await members.leave_member(caller.tenant, member_id)
    return _view(record.namespace, record.name, record.member_key, "offline")


TOOLS = (join, leave)


def register(mcp: QuickMCP) -> None:
    """The membership tools, run plainly: neither is a task (MCP-12)."""
    for tool in TOOLS:
        mcp.tool(tool, annotations=ANNOTATIONS)
