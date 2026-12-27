"""Who a request is from, and how it wants the surface shaped (MCP-1, MCP-37).

``Caller`` is built once per call from the request's headers and query, a header
beating a query parameter. A tool takes it as ``Inject[Caller]`` and a route builds
it from its own request, so no tool has an identity argument. Its ``agent`` is the
caller's identity (AUTH-3, STA-1): its name, who signed in and its client.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Any, Literal
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.requests import Request

from .backends.base import SLUG
from .config import address, canonical
from .domain import (
    A2A_ANONYMOUS,  # the doors read both defaults from here
    ANONYMOUS,
    DEFAULT_TENANT,
    EVERY,
    NO_NAMES,
    InvalidRequest,
    Person,
    Selection,
    new_id,
    slug_refusal,
    tenant_slug,
)
from .domain.identity import (
    A2A_CLIENT,
    OTHER,
    client_slug,
    identity_of,
    is_identity,
    parts,
    plain,
    subject_part,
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
# What kubed-mcp's carry writes for a tasked call's worker (MCP-16).
CARRIED_AGENT = "hotline-carried-agent"
CARRIED_TASK = "hotline-carried-task"
# The mode and the selection as the live request gave them: a worker has no query.
CARRIED_TOOLS = "hotline-carried-tools"
CARRIED_AGENTS = "hotline-carried-agents"
# The tenant the live request named, validated: a worker has no header or query.
CARRIED_TENANT = "hotline-carried-tenant"


class Caller(BaseModel):
    """One request's caller. ``agent`` is its identity (AUTH-3, STA-1), a no name's
    plain. The name is self-asserted: a deployment that keeps callers apart has its
    gateway set ``Hotline-Agent`` from a verified claim. The ``sender`` is who signed
    in (``sender_of``), None with no sign-in; ``client`` and ``subject`` are the
    identity's parts (AUTH-4)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent: str = Field(default=ANONYMOUS, validate_default=True)
    tasks: Literal["auto", "off"] = "auto"
    tools: Literal["directory", "agents", "off"] = "directory"
    agents: Selection = EVERY
    tenant: str
    sender: Person | None = None
    client: str = OTHER
    subject: str = ""

    @field_validator("agent")
    @classmethod
    def _an_address(cls, value: str) -> str:
        """An identity as it is, or a plain address as ``namespace/name``, a bare
        name in ``default``. A door has refused anything else, so a part that is no
        slug is a programming error."""
        if is_identity(value):
            return value
        if not _is_address(value):
            raise ValueError("a caller is an address")
        return canonical(value)

    @model_validator(mode="before")
    @classmethod
    def _parts_of(cls, data: object) -> object:
        """An identity given alone gives its ``client`` and ``subject``."""
        if isinstance(data, dict) and is_identity(str(data.get("agent", ""))):
            _, subject, client = parts(data["agent"])
            data = {"client": client, "subject": subject, **data}
        return data

    @model_validator(mode="after")
    def _its_parts(self) -> Caller:
        """An identity's ``client`` and ``subject`` are its own."""
        _, subject, client = parts(self.agent)
        if client is not None and (client, subject) != (self.client, self.subject):
            raise ValueError("a caller's client and subject are its identity's")
        return self

    @property
    def name(self) -> str:
        """The caller's plain ``<namespace>/<name>`` (MCP-37)."""
        return plain(self.agent)

    @property
    def named(self) -> bool:
        """Whether the caller has a name (MCP-37): the two default callers,
        ``anonymous`` and ``a2a``, have none, whether by default or by header. On a
        worker the agent is the carried one, so this is too."""
        return self.name not in NO_NAMES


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


def a2a_caller(
    request: Request, *, params: Mapping[str, object] | None = None
) -> Caller:
    """An A2A request's caller: its name alone, read as ``agent_of`` reads it, else
    ``a2a`` (A2A-8), with its tenant (``tenant_of``); its client is always ``a2a``
    (AUTH-4)."""
    name = agent_of(request, default=A2A_ANONYMOUS)
    return _caller(name, tenant_of(request, params=params), A2A_CLIENT)


def touching_of(request: Request | None, *, client: str | None = None) -> Caller | None:
    """The caller a door touches an inbox for (MAIL-23): ``request``'s, read as
    ``caller_of`` reads its name and tenant, or the process's with no request; None
    for a no name (MCP-37) or a bad name or tenant. Never raises. ``client`` is A2A's
    (``A2A_CLIENT``), else kubed-mcp's (AUTH-4)."""
    from kubed.mcp.request import request_values

    try:
        if request is None:
            name = _process_agent()
        else:
            values = request_values(request)
            query, headers = values if values is not None else ({}, {})
            name = _agent(_read(query, headers, AGENT), ANONYMOUS)
        if name in NO_NAMES:
            return None
        return _caller(name, tenant_of(request), client or _client())
    except InvalidRequest:
        return None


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


def _principal() -> Any:
    """kubed-mcp's ``principal()`` when someone signed in, None for anonymous, no
    sign-in, Docket work, or outside a request to a QuickMCP."""
    from kubed.mcp.auth import principal

    try:
        who = principal()
    except (LookupError, RuntimeError):
        return None
    if who is None or who.kind == "anonymous":
        return None
    return who


def sender_of() -> Person | None:
    """Who signed in to make the request being served (AUTH-1), as ``_principal``
    reads it from kubed-mcp's ``principal()``, never from a header. On an MCP task's
    worker it is the carried principal. None with no sign-in (anonymous), outside a
    request to a QuickMCP, on a server without the sign-in components, and in Docket
    work, which reads the sender from its task instead.

    A JWT's user name is its ``preferred_username``, else its subject; the server
    token's admin has none, so it is ``{admin, admin}``.
    """
    who = _principal()
    if who is None:
        return None
    return Person(subject=who.subject, username=who.username or who.subject)


def subject_of() -> str:
    """The subject part of who signed in (STA-1), as ``_principal`` reads it: empty
    with no sign-in. What a refusal is judged by (MAIL-35), with ``sender_of``."""
    who = _principal()
    return "" if who is None else subject_part(who.kind, who.subject)


def _client() -> str:
    """The request's client as kubed-mcp works it out (AUTH-4), ``other`` when it
    can't."""
    from kubed.mcp import client

    try:
        return client_slug(client.current().name)
    except (LookupError, RuntimeError):
        return OTHER


def _caller(name: str, tenant: str, client: str, **values: Any) -> Caller:
    """The caller named ``name`` (canonical): its identity from who signed in and
    ``client``, a no name's plain (AUTH-3)."""
    subject = subject_of()
    agent = name if name in NO_NAMES else identity_of(name, subject, client)
    return Caller(
        agent=agent,
        tenant=tenant,
        sender=sender_of(),
        client=client,
        subject=subject,
        **values,
    )


def _carried_agent(value: str) -> str:
    """A worker's carried caller: an identity, or a plain address as given; anything
    else is refused as a bad header is."""
    if is_identity(value):
        return value
    return _agent(value, ANONYMOUS)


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
    """The caller of ``request``, or of the current MCP call when None: its identity
    (AUTH-3) from its name, who signed in and its client (AUTH-4).

    A header beats a query parameter. A bad value is refused with the header named,
    never quoted, and so is a full address in ``Hotline-Agent`` (MAIL-25). On a
    worker the identity, the tools mode and the selection are the ones the carry
    snapshotted (the query is lost there); on a live request ``hotline-carried-*`` is
    ignored. Off HTTP the name is the process's ``HOTLINE_AGENT`` and every other
    value is its default.
    """
    from kubed.mcp.request import request_values

    values = request_values(request)
    if values is None:
        name = _process_agent() if request is None else canonical(default)
        return _caller(name, tenant_of(request), _client())
    query, headers = values

    agent = _read(query, headers, AGENT)
    tools = _read(query, headers, TOOLS)
    carried_agent: str | None = None
    if request is None and on_worker():
        carried_agent = _read({}, headers, (CARRIED_AGENT, ""))
        tools = _read({}, headers, (CARRIED_TOOLS, ""))
    name = _agent(agent, default)
    tasks = _read(query, headers, TASKS) or "auto"
    if tasks not in ("auto", "off"):
        raise InvalidRequest("Hotline-Tasks must be auto or off.")
    tools = tools or "directory"
    if tools not in ("directory", "agents", "off"):
        raise InvalidRequest("Hotline-Tools must be directory, agents or off.")
    shaped = {
        "tasks": tasks,
        "tools": tools,
        "agents": selection_of(request),
    }
    if carried_agent is not None:
        return Caller(
            agent=_carried_agent(carried_agent),
            tenant=tenant_of(request),
            sender=sender_of(),
            **shaped,
        )
    return _caller(name, tenant_of(request), _client(), **shaped)


def carried(request: Request) -> Mapping[str, str | None]:
    """What kubed-mcp's carry snapshots for a tasked call's worker (MCP-16): the
    caller's identity (AUTH-3), so a worker whose bearer has expired keeps it, the
    mode and selection (a worker has no query), and the task id the hub will use.
    Overwrites any value the client sent; None deletes it."""
    from kubed.mcp.request import request_values

    values = request_values(request)
    query, headers = values if values is not None else ({}, {})

    caller = caller_of(request)
    return {
        CARRIED_AGENT: caller.agent,
        CARRIED_TOOLS: _read(query, headers, TOOLS),
        CARRIED_AGENTS: _ascii(_read_all(query, headers, AGENTS)),
        CARRIED_TENANT: caller.tenant,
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
