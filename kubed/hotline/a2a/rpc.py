"""The JSON-RPC endpoint's one entry (A2A-3, A2A-4, A2A-7, A2A-8, A2A-12 to A2A-15).

``serve`` checks a request in this order, and the first check that fails answers:
the agent (404), the JSON (``-32700``, HTTP 400), the request's shape (``-32600``,
HTTP 400), the ``A2A-Version`` (``-32009``), the method (``-32004`` or ``-32601``),
the caller's agent, the only other header read, and the params (``-32602``). Only
then does a method run, under ``errors.refusals``. Every JSON-RPC error after the
shape's is HTTP 200. No error text quotes a header, a method name or a path segment
the client sent.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..caller import A2A_ANONYMOUS, Caller, agent_of
from ..domain import UnknownAgent
from ..hub import Directory
from .errors import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    UNSUPPORTED_OPERATION,
    VERSION_NOT_SUPPORTED,
    A2AError,
    refusals,
)
from .service import A2A, METHODS, UNSUPPORTED

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

_ISSUE = "kubed-io/hotline#7"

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

VERSION = "A2A-Version"
SPOKEN = re.compile(r"1\.0(\.\d+)?", re.ASCII)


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
        problems = []
        for problem in invalid.errors(include_url=False, include_input=False):
            where = ".".join(map(str, problem["loc"]))
            problems.append(f"{where}: {problem['msg']}" if where else problem["msg"])
        raise A2AError(
            INVALID_PARAMS, "Invalid params: " + "; ".join(problems)
        ) from None


async def _exists(mcp: QuickMCP, agent: str) -> bool:
    """Whether the directory has the agent at any status: a disabled agent's
    endpoint still reads its tasks."""
    try:
        await (await mcp.resolve(Directory)).card(agent)
    except UnknownAgent:
        return False
    return True


async def serve(mcp: QuickMCP, request: Request, agent: str | None) -> Response:
    """Answers a JSON-RPC request for the agent at the address ``agent``; None is
    the default endpoint with no default agent."""
    if agent is None:
        return not_found(NO_DEFAULT)
    if not await _exists(mcp, agent):
        return not_found(NO_RPC_AGENT)

    try:
        payload = _json(await request.body())
    except (ValueError, RecursionError):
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
    if name in UNSUPPORTED:
        text = NOT_SUPPORTED.format(method=name)
        return JSONResponse(error(id, UNSUPPORTED_OPERATION, text))
    method = METHODS.get(name)
    if method is None:
        return JSONResponse(error(id, METHOD_NOT_FOUND, NOT_A_METHOD))

    a2a = await mcp.resolve(A2A)
    try:
        with refusals():
            # Only the agent: A2A routes by its URL, never by Hotline-Agents (A2A-8).
            caller = Caller(agent=agent_of(request, default=A2A_ANONYMOUS))
            params = _params(method.params, payload.get("params"))
            handler = getattr(a2a, method.handler)
            if method.streams:
                handler(agent, caller, params)
                raise NotImplementedError(f"A2A-10, A2A-11: the stream: {_ISSUE}")
            answer = await handler(agent, caller, params)
    except A2AError as refused:
        return JSONResponse(error(id, refused.code, refused.message))
    return JSONResponse(result(id, answer))
