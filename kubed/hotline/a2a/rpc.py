"""The JSON-RPC endpoint's one entry (A2A-3, A2A-4, A2A-7, A2A-8, A2A-12 to A2A-15).

``serve`` checks a request in this order, and the first check that fails answers:
the agent (404, judged in the tenant the request hints at: ``params.tenant``, then
``Hotline-Tenant``, then ``?tenant=``, else ``default``; a hint that is bad or
conflicting is read as far as it goes and never refuses here), the JSON (``-32700``,
HTTP 400), the request's shape (``-32600``, HTTP 400), the ``A2A-Version``
(``-32009``), the method (``-32003``, ``-32004`` or ``-32601``), the tenant and the
caller's agent, the only other headers read, and the params (``-32602``: a bad or
conflicting tenant first). Only then does a method run, under ``errors.refusals``.
Every JSON-RPC error after the shape's is HTTP 200. No error text quotes a header,
the version, an unknown method's name, or a params value other than a task or context
id. An agent or a method a text names is one the server knows: the configured agent
the URL matched, or a method in ``UNSUPPORTED``.

A streaming method's first frame is awaited under the same table, so a refusal there
is a plain JSON-RPC error. After it, the answer is Server-Sent Events: each event's
data one JSON-RPC response, and an error after the first frame the last event
(A2A-10, A2A-11).
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from ..caller import Caller, a2a_caller, tenant_of
from ..domain import (
    DEFAULT_TENANT,
    HotlineError,
    InvalidRequest,
    NotAccepted,
    UnknownAgent,
)
from ..hub import Directory, Hub
from .errors import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    PUSH_NOT_SUPPORTED,
    UNSUPPORTED_OPERATION,
    VERSION_NOT_SUPPORTED,
    A2AError,
    invalid_params,
    refusals,
)
from .service import A2A, METHODS, NO_PUSH, UNSUPPORTED

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

NO_RPC_AGENT = "No such agent."
NO_DEFAULT = "No default agent."
NOT_JSON = "The body isn't JSON."
NOT_A_REQUEST = "The body isn't a JSON-RPC 2.0 request with a method and an id."
BAD_VERSION = "A2A-Version must be 1.0 or 1.0.x: this server speaks A2A 1.0 only."
NOT_A_METHOD = (
    "That isn't an A2A 1.0 method; A2A 1.0 names them in PascalCase, such as "
    "SendMessage."
)
NOT_SUPPORTED = "{method} isn't supported by Hotline."
PUSH_NOT_SENT = "Hotline doesn't send push notifications yet."

VERSION = "A2A-Version"
SPOKEN = re.compile(r"1\.0(\.\d+)?", re.ASCII)

# Server-Sent Events: a frame of None is the comment that keeps the stream open.
EVENT_STREAM = "text/event-stream"
KEEP_ALIVE = ": keep-alive\n\n"


def not_found(detail: str) -> Response:
    """The 404 of an A2A route: a fixed text, never a list of agents."""
    return JSONResponse({"error": "not_found", "detail": detail}, status_code=404)


def result(id: str | int | None, model: BaseModel) -> dict[str, Any]:
    """A JSON-RPC answer holding ``model`` as A2A's camelCase JSON."""
    return {
        "jsonrpc": "2.0",
        "id": id,
        "result": model.model_dump(mode="json", by_alias=True, exclude_none=True),
    }


def error(id: str | int | None, code: int, message: str) -> dict[str, Any]:
    """A JSON-RPC error. ``id`` is kept when None, as JSON-RPC requires."""
    return {"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}}


def event(answer: dict[str, Any]) -> str:
    """One Server-Sent Event whose data is the JSON-RPC ``answer``."""
    return f"data: {json.dumps(answer, separators=(',', ':'))}\n\n"


async def _events(
    id: str | int, first: BaseModel, frames: AsyncIterator[BaseModel | None]
) -> AsyncIterator[str]:
    """``first``, then every frame as an event, each under ``id``. An error is the
    last event. A client that hangs up cancels this and nothing else: a frame only
    reads the task's record."""
    async with aclosing(frames):
        yield event(result(id, first))
        try:
            with refusals():
                async for frame in frames:
                    yield KEEP_ALIVE if frame is None else event(result(id, frame))
        except A2AError as refused:
            yield event(error(id, refused.code, refused.message))


def _id_of(payload: Any) -> str | int | None:
    """The request's id when it is one JSON-RPC allows: a string or an integer."""
    found = payload.get("id") if isinstance(payload, dict) else None
    if isinstance(found, bool) or not isinstance(found, (str, int)):
        return None
    return found


def _json(body: bytes) -> Any:
    """``body`` as ``json.loads`` reads it, refused with a ``ValueError`` when it holds
    a lone surrogate (``"\\ud800"``, or its UTF-8 bytes), which no store key, log
    line or answer can hold."""
    payload = json.loads(body)
    json.dumps(payload, ensure_ascii=False).encode()  # UnicodeEncodeError
    return payload


def _version(request: Request) -> str | None:
    """The ``A2A-Version`` header, else the query parameter, stripped."""
    found = request.headers.get(VERSION)
    if found is None:
        found = request.query_params.get(VERSION)
    return None if found is None else found.strip()


def _params(model: type[BaseModel], params: Any) -> BaseModel:
    """``params`` as ``model``, a missing or null one as ``{}``; refused with
    pydantic's own messages, which never carry the input. A ``params`` that isn't
    an object is refused, a falsy one too."""
    try:
        return model.model_validate({} if params is None else params)
    except ValidationError as invalid:
        raise A2AError(INVALID_PARAMS, invalid_params(invalid)) from None


def _mapping(params: Any) -> dict[str, Any] | None:
    """``params`` when it is an object, else None: ``_params`` refuses the rest."""
    return params if isinstance(params, dict) else None


def _hinted_tenant(request: Request, payload: Any) -> str:
    """The tenant the request hints at, for the agent's 404 only; never raises. The
    body may not be JSON yet, so a bad or conflicting hint falls back to the request's
    own, then to ``default``: ``serve`` refuses it later, in its place in the order."""
    params = _mapping(payload.get("params")) if isinstance(payload, dict) else None
    for given in (params, None):
        try:
            return tenant_of(request, params=given)
        except InvalidRequest:
            continue
    return DEFAULT_TENANT


async def _exists(mcp: QuickMCP, tenant: str, agent: str, caller: str | None) -> bool:
    """Whether the directory has the agent in the tenant at any status: a disabled
    agent's endpoint still reads its tasks. ``agent`` may be a full address; a shared
    plain name is the inbox of ``caller``'s (an identity) subject, when that settles
    it (MAIL-25)."""
    try:
        await (await mcp.resolve(Directory)).card(tenant, agent, caller=caller)
    except UnknownAgent:
        return False
    return True


async def _read_caller(
    mcp: QuickMCP, request: Request, payload: Any
) -> Caller | HotlineError:
    """The request's caller, read once and owned once (``Directory.own``), or the
    refusal reading it gave: ``serve`` raises that in its place in the order, so a
    bad header or tenant never refuses the agent's 404 check."""
    params = _mapping(payload.get("params")) if isinstance(payload, dict) else None
    try:
        hub = await mcp.resolve(Hub)
        return await hub.directory.own(a2a_caller(request, params=params))
    except HotlineError as refused:
        return refused


async def serve(
    mcp: QuickMCP, request: Request, agent: str | None = None, *, default: bool = False
) -> Response:
    """Answers a JSON-RPC request for the agent at the address ``agent``. With
    ``default`` the agent is the default endpoint's, the one of the tenant the request
    hints at; none is the 404 ``NO_DEFAULT``."""
    body = await request.body()
    try:
        payload: Any = _json(body)
    except (ValueError, RecursionError):
        payload = None
        parsed = False
    else:
        parsed = True
    hinted = _hinted_tenant(request, payload)
    if default:
        agent = await (await mcp.resolve(A2A)).default_agent(hinted)
    if agent is None:
        return not_found(NO_DEFAULT)
    caller = await _read_caller(mcp, request, payload)
    identity = None if isinstance(caller, HotlineError) else caller.agent
    if not await _exists(mcp, hinted, agent, identity):
        return not_found(NO_RPC_AGENT)

    if not parsed:
        return JSONResponse(error(None, PARSE_ERROR, NOT_JSON), status_code=400)
    id = _id_of(payload)
    if (
        id is None
        or payload.get("jsonrpc") != "2.0"
        or not isinstance(payload.get("method"), str)
    ):
        return JSONResponse(error(id, INVALID_REQUEST, NOT_A_REQUEST), status_code=400)

    version = _version(request)
    if version is None or not SPOKEN.fullmatch(version):
        return JSONResponse(error(id, VERSION_NOT_SUPPORTED, BAD_VERSION))
    name = payload["method"]
    if name in NO_PUSH:
        return JSONResponse(error(id, PUSH_NOT_SUPPORTED, PUSH_NOT_SENT))
    if name in UNSUPPORTED:
        text = NOT_SUPPORTED.format(method=name)
        return JSONResponse(error(id, UNSUPPORTED_OPERATION, text))
    method = METHODS.get(name)
    if method is None:
        return JSONResponse(error(id, METHOD_NOT_FOUND, NOT_A_METHOD))

    a2a = await mcp.resolve(A2A)
    try:
        with refusals():
            # The agent and the tenant only: A2A routes by its URL, never by
            # Hotline-Agents (A2A-8). The tenant's own refusal is -32602 (TNT-6).
            if isinstance(caller, HotlineError):
                raise caller
            hub = await mcp.resolve(Hub)
            # A request with a name makes its inbox (MAIL-23); A2A's default has none.
            await hub.touch(caller.tenant, caller)
            params = _params(method.params, payload.get("params"))
            handler = getattr(a2a, method.handler)
            if not method.streams:
                answer = await handler(agent, caller, params)
            else:
                frames = handler(agent, caller, params)
                # The first frame is the task: a refusal before it is plain JSON.
                answer = await anext(frames)
    except NotAccepted:
        # An agent that refuses this caller is an agent that isn't there (A2A-7).
        return not_found(NO_DEFAULT if default else NO_RPC_AGENT)
    except A2AError as refused:
        return JSONResponse(error(id, refused.code, refused.message))
    if not method.streams:
        return JSONResponse(result(id, answer))
    return StreamingResponse(
        _events(id, answer, frames),
        media_type=EVENT_STREAM,
        # NGINX buffers a proxied answer unless told not to.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
