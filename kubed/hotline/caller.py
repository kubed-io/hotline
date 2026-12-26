"""Who a request is from, and how it wants the surface shaped (MCP-1, MCP-2).

``Caller`` is built once per call from the request's headers and query, a header
beating a query parameter. A tool takes it as ``Inject[Caller]`` and a route builds
it from its own request, so no tool has an identity argument.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Literal
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.requests import Request

from .backends.base import SLUG
from .config import address, canonical
from .domain import (
    A2A_ANONYMOUS,  # noqa: F401 - the doors read both defaults from here
    ANONYMOUS,
    DEFAULT_TENANT,
    EVERY,
    NO_NAMES,
    InvalidRequest,
    Selection,
    new_id,
    slug_refusal,
    tenant_slug,
)

# MCP-1's refusal of a bad ``Hotline-Agent`` or ``?agent=``: it names the header and has
# no place a value could have gone.
BAD_AGENT = (
    "Hotline-Agent must be a name or namespace/name, each a slug: lowercase letters, "
    "digits and hyphens, at most 64 characters."
)

# The same refusal for a bad ``HOTLINE_AGENT``: it names the variable, never the value.
BAD_PROCESS_AGENT = (
    "HOTLINE_AGENT must be a name or namespace/name, each a slug: lowercase letters, "
    "digits and hyphens, at most 64 characters."
)

# (header, query parameter), headers lowercased as request_values() returns them.
AGENT = ("hotline-agent", "agent")
TASKS = ("hotline-tasks", "tasks")
TOOLS = ("hotline-tools", "tools")
AGENTS = ("hotline-agents", "agents")
TENANT = ("hotline-tenant", "tenant")
# A member's own key and token (MBR-7): headers only, never a query parameter, which a
# URL would carry into a log. Neither is carried: a tool call strips both once it has
# bound the member.
MEMBER_KEY = "hotline-member-key"
MEMBER_TOKEN = "hotline-member-token"
# The member address ``HotlineVisibility`` resolved on the live request from the key
# and token, and wrote on every MCP call (a worker's snapshot too): never the token.
CARRIED_MEMBER = "hotline-carried-member"
# Beside it, the member key that proved it, so a worker knows the member's box
# whatever its address has become by then (MAIL-22).
CARRIED_KEY = "hotline-carried-member-key"
# Where ``HotlineVisibility`` notes, on the live request's ASGI scope, the member it
# resolved. A scope is the server's own: a client's header can't write it, which is why
# ``caller_of`` reads the member from here and never from the client's headers.
BOUND_MEMBER = "hotline.member"
# Beside it, the member key that was proven: what the inbox's hooks read for a box,
# a read nested in a tool call included, whose key and token that call stripped.
BOUND_KEY = "hotline.member_key"
# What kubed-mcp's carry writes for a tasked call's worker (MCP-16).
CARRIED_AGENT = "hotline-carried-agent"
CARRIED_TASK = "hotline-carried-task"
# The mode and the selection as the live request gave them: a worker has no query.
CARRIED_TOOLS = "hotline-carried-tools"
CARRIED_AGENTS = "hotline-carried-agents"
# The tenant the live request named, validated: a worker has no header or query.
CARRIED_TENANT = "hotline-carried-tenant"


class Caller(BaseModel):
    """One request's caller. Self-asserted: a deployment that keeps callers apart
    has its gateway set ``Hotline-Agent`` from a verified claim."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent: str = Field(default=ANONYMOUS, validate_default=True)
    tasks: Literal["auto", "off"] = "auto"
    tools: Literal["directory", "agents", "off"] = "directory"
    agents: Selection = EVERY
    tenant: str
    # The agent is a member proven by its key and token on this request, not an
    # address the client wrote: only then are its task's states mailed to it
    # (MAIL-22), and does a send's result link its inbox (MCP-33).
    bound: bool = False
    # The member key that proved ``agent``, when ``bound``: an identifier, never the
    # token. A sender's own box, whatever its address becomes (MAIL-22).
    member_key: str | None = None

    @field_validator("agent")
    @classmethod
    def _an_address(cls, value: str) -> str:
        """The caller as ``namespace/name``, a bare name in ``default``. A door has
        refused anything else, so a part that is no slug is a programming error."""
        if not _is_address(value):
            raise ValueError("a caller is an address")
        return canonical(value)

    @property
    def named(self) -> bool:
        """Whether the caller has a name (MCP-37): the two default callers,
        ``anonymous`` and ``a2a``, have none, whether by default or by header. On a
        worker the agent is the carried one, so this is too."""
        return self.agent not in NO_NAMES


def _is_address(value: str) -> bool:
    """True when every part of ``value`` is a slug: a name, or ``namespace/name``."""
    return all(re.fullmatch(SLUG, part) for part in address(value))


def _read(
    query: Mapping[str, list[str]],
    headers: Mapping[str, list[str]],
    names: tuple[str, str],
) -> str | None:
    """One value, a header beating a query parameter; stripped, None when blank."""
    header, param = names
    found = headers.get(header) or query.get(param)
    return found[0].strip() or None if found else None


def _read_all(
    query: Mapping[str, list[str]],
    headers: Mapping[str, list[str]],
    names: tuple[str, str],
) -> str | None:
    """Every value of a repeatable setting, a header beating a query parameter whole:
    each stripped, blanks dropped, joined with ``,`` (a repeat is OR, as a comma is);
    None when nothing is left."""
    header, param = names
    found = headers.get(header) or query.get(param) or []
    kept = [value.strip() for value in found if value.strip()]
    return ",".join(kept) or None


def _ascii(text: str | None) -> str | None:
    """``text`` with each non-ASCII character percent-encoded: the carry holds latin-1
    only. A valid selection is ASCII, but the carry copies the raw text, so this
    keeps the carry latin-1 whatever reaches it."""
    if text is None:
        return None
    return "".join(c if c.isascii() else quote(c, safe="") for c in text)


def on_worker() -> bool:
    """True only in a tasked call's worker, never in a request handler."""
    from kubed.mcp.container import WORKER

    return WORKER.get() is not None


def _agent(value: str | None, default: str) -> str:
    """MCP-1's rule for the caller: a name or ``namespace/name``, each a slug, read as
    ``<namespace>/<name>`` (a bare name is in ``default``); ``default`` when none is
    given. The one parser of the header and the query. The refusal names the header and
    never quotes the value."""
    if value is None:
        return canonical(default)
    if not _is_address(value):
        raise InvalidRequest(BAD_AGENT)
    return canonical(value)


def agent_of(request: Request, *, default: str = ANONYMOUS) -> str:
    """The caller's agent alone, as ``<namespace>/<name>``: ``Hotline-Agent``, then
    ``?agent=``, then ``default``. No other header is read, so none is refused: what
    A2A, which routes by its URL, takes (A2A-8)."""
    from kubed.mcp.request import request_values

    values = request_values(request)
    if values is None:
        return canonical(default)
    query, headers = values
    return _agent(_read(query, headers, AGENT), default)


def name_of(request: Request) -> str | None:
    """The name ``request`` gives, read as ``agent_of`` reads it, or None when it
    gives none (MCP-37's no names) or a bad one: what a door touches an inbox with
    (MAIL-23), which never refuses."""
    try:
        agent = agent_of(request)
    except InvalidRequest:
        return None
    return None if agent in NO_NAMES else agent


def process_name() -> str | None:
    """The name of a call with no request, as ``name_of`` reads a request's: the
    process's ``HOTLINE_AGENT``, or None when it gives none or a bad one."""
    try:
        agent = _process_agent()
    except InvalidRequest:
        return None
    return None if agent in NO_NAMES else agent


def _process_tenant() -> str:
    """The tenant of a call with no request (stdio): the process's ``HOTLINE_TENANT``,
    else ``default`` when it is unset or blank. One that is set and no slug is
    refused, naming the variable and never quoting it: a mistyped tenant must not
    quietly be ``default``. Never read where a request exists.

    "No request" means stdio today and nothing else: in an HTTP server a path B job
    (``work.turn``, ``work.expire_mail``) never calls ``tenant_of``, a path A worker
    has the carry, and the handshake's instructions run on the live request. A new
    request-less caller in an HTTP server must not rely on this."""
    named = (os.environ.get("HOTLINE_TENANT") or "").strip()
    if not named:
        return DEFAULT_TENANT
    try:
        return tenant_slug(named)
    except InvalidRequest:
        raise InvalidRequest(slug_refusal("HOTLINE_TENANT")) from None


def _process_agent() -> str:
    """The caller of a call with no request (stdio): the process's ``HOTLINE_AGENT``,
    read as ``_agent`` reads a header, else ``anonymous`` (no name) when it is unset
    or blank. One that is set and no address is refused, naming the variable and
    never quoting it. Never read where a request exists; the request-less cases are
    ``_process_tenant``'s: stdio carries nothing to a worker, which shares this
    process's environment."""
    named = (os.environ.get("HOTLINE_AGENT") or "").strip()
    if not named:
        return canonical(ANONYMOUS)
    try:
        return _agent(named, ANONYMOUS)
    except InvalidRequest:
        raise InvalidRequest(BAD_PROCESS_AGENT) from None


def tenant_of(
    request: Request | None = None, *, params: Mapping[str, object] | None = None
) -> str:
    """The request's tenant: ``Hotline-Tenant``, then ``?tenant=``, else ``default``;
    on a worker the carried one, and off HTTP the process's ``HOTLINE_TENANT``, else
    ``default``. A bad value is refused naming the header, never quoted.

    ``params`` is an A2A request's own: a ``tenant`` in it must be a string, blank
    is unset, and one that differs from the header or query is refused.
    """
    from kubed.mcp.request import request_values

    named: str | None = None
    values = request_values(request)
    if values is None:
        named = _process_tenant() if request is None else None
    else:
        query, headers = values
        if request is None and on_worker():
            found = _read({}, headers, (CARRIED_TENANT, ""))
        else:
            found = _read(query, headers, TENANT)
        named = tenant_slug(found) if found is not None else None
    if params is not None and "tenant" in params:
        given = params["tenant"]
        if not isinstance(given, str):
            raise InvalidRequest("tenant must be a string.")
        if given.strip():
            try:
                own = tenant_slug(given.strip())
            except InvalidRequest:
                raise InvalidRequest(slug_refusal("tenant")) from None
            if named is not None and named != own:
                raise InvalidRequest(
                    "params.tenant and Hotline-Tenant name different tenants."
                )
            named = own
    return named or DEFAULT_TENANT


def selection_of(request: Request | None = None) -> Selection:
    """The request's selection: every ``Hotline-Agents`` header, else every ``?agents=``
    parameter, repeats joined as OR (MCP-1, MCP-23). On a worker the carried one, and
    off HTTP every agent. A bad item is refused naming the header. No other header is
    read, so none is refused."""
    from kubed.mcp.request import request_values

    values = request_values(request)
    if values is None:
        return EVERY
    query, headers = values
    if request is None and on_worker():
        return Selection.parse(_read_all({}, headers, (CARRIED_AGENTS, "")))
    return Selection.parse(_read_all(query, headers, AGENTS))


def caller_of(request: Request | None = None, *, default: str = ANONYMOUS) -> Caller:
    """The caller of ``request``, or of the current MCP call when None.

    A header beats a query parameter. A bad value is refused with the header named,
    never quoted. On a worker the agent, the tools mode and the selection are the ones
    the carry snapshotted (the query is lost there); on a live request
    ``hotline-carried-*`` is ignored. Off HTTP the agent is the process's
    ``HOTLINE_AGENT`` and every other value is its default.

    A member's address is the caller only where it was resolved from a key and a token:
    on a worker from the carry, on a live call from what ``HotlineVisibility`` bound to
    it. Never from a raw ``Hotline-Carried-Member`` header, which is the client's own.
    """
    from kubed.mcp.request import request_values

    values = request_values(request)
    if values is None:
        agent = _process_agent() if request is None else canonical(default)
        return Caller(agent=agent, tenant=tenant_of(request))
    query, headers = values

    agent = _read(query, headers, AGENT)
    tools = _read(query, headers, TOOLS)
    if request is None and on_worker():
        agent = _read({}, headers, (CARRIED_AGENT, "")) or agent
        tools = _read({}, headers, (CARRIED_TOOLS, ""))
    agent = _agent(agent, default)
    proven = False
    key: str | None = None
    if request is None:
        # A member's own address, resolved from its key and token by
        # ``HotlineVisibility`` on every MCP call. On a worker it is in the carry,
        # whose snapshot that middleware wrote; on a live call it is what the
        # middleware bound, and none where no hook ran (the handshake): the client's
        # own header there is never trusted. A route's request is the client's too.
        worker = on_worker()
        found = _read({}, headers, (CARRIED_MEMBER, "")) if worker else bound_member()
        agent = found or agent
        proven = found is not None
        if proven:
            key = _read({}, headers, (CARRIED_KEY, "")) if worker else bound_key()
    tasks = _read(query, headers, TASKS) or "auto"
    if tasks not in ("auto", "off"):
        raise InvalidRequest("Hotline-Tasks must be auto or off.")
    tools = tools or "directory"
    if tools not in ("directory", "agents", "off"):
        raise InvalidRequest("Hotline-Tools must be directory, agents or off.")
    return Caller(
        agent=agent,
        bound=proven,
        member_key=key if proven else None,
        tasks=tasks,  # type: ignore[arg-type]
        tools=tools,  # type: ignore[arg-type]
        agents=selection_of(request),
        tenant=tenant_of(request),
    )


def bound_member() -> str | None:
    """The member address ``HotlineVisibility`` bound to the live MCP call, or None:
    no member, no hook yet (the handshake), or no live request."""
    from kubed.mcp.request import get_http_request

    try:
        found = get_http_request().scope.get(BOUND_MEMBER)
    except RuntimeError:  # no live HTTP request
        return None
    return found if isinstance(found, str) and found else None


def bound_key() -> str | None:
    """The member key ``HotlineVisibility`` proved and bound to the live MCP call,
    beside ``bound_member()``'s address, or None: what the inbox's hooks read for a
    box once the key and token are proven (MCP-34)."""
    from kubed.mcp.request import get_http_request

    try:
        found = get_http_request().scope.get(BOUND_KEY)
    except RuntimeError:  # no live HTTP request
        return None
    return found if isinstance(found, str) and found else None


def member_of(request: Request | None = None) -> tuple[str | None, str | None]:
    """The member key and token the request's headers carry, None for each that is
    absent or blank. Never in ``Caller``, so no repr, log or snapshot holds the token;
    only a member's proof reads it (``HotlineVisibility`` and ``a2a://inbox``'s
    hooks), and hands it straight to ``Members`` or ``Mail``."""
    from kubed.mcp.request import request_values

    values = request_values(request)
    if values is None:
        return None, None
    headers = values[1]
    return (
        _read({}, headers, (MEMBER_KEY, "")),
        _read({}, headers, (MEMBER_TOKEN, "")),
    )


def carried(request: Request) -> Mapping[str, str | None]:
    """What kubed-mcp's carry snapshots for a tasked call's worker (MCP-16): the
    caller, the mode and selection (a worker has no query), and the task id the hub
    will use. Overwrites any value the client sent; None deletes it."""
    from kubed.mcp.request import request_values

    values = request_values(request)
    query, headers = values if values is not None else ({}, {})

    return {
        CARRIED_AGENT: caller_of(request).agent,
        CARRIED_TOOLS: _read(query, headers, TOOLS),
        CARRIED_AGENTS: _ascii(_read_all(query, headers, AGENTS)),
        CARRIED_TENANT: caller_of(request).tenant,
        CARRIED_TASK: new_id("tsk"),
    }


def carried_task() -> str | None:
    """The task id the carry minted, on a worker; None on a live request or stdio."""
    from kubed.mcp.request import request_values

    if not on_worker():
        return None
    values = request_values()
    if values is None:
        return None
    found = values[1].get(CARRIED_TASK)
    return found[0] if found else None
