"""``route``: a described HTTP route, as kubed-mcp's ``mcp.route`` will declare it.

``route(mcp, method, path, ...)`` here becomes ``mcp.route(method, path, ...)`` with
the same keywords (OAS-2). It serves the function through ``mcp.custom_route`` and
keeps the declaration, which the tests read and kubed-mcp will build the OpenAPI
document from. It builds no document.
"""

from __future__ import annotations

import weakref
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, TypeVar

from pydantic import BaseModel
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

T = TypeVar("T")
Handler = Callable[[Request], Awaitable[Response]]


class Error(BaseModel):
    """kubed-mcp's built-in error body (OAS-6)."""

    error: str
    detail: str | None = None


@dataclass(frozen=True)
class Param:
    """A query or header parameter (OAS-2). Path parameters come from the path."""

    name: str
    in_: Literal["query", "header"]
    schema: Any = str
    required: bool = False
    description: str | None = None


@dataclass(frozen=True)
class Declared:
    """One route as it was declared."""

    method: str
    path: str
    operation_id: str
    body: Any = None
    response: Any = None
    errors: Mapping[int, str] = field(default_factory=dict)
    parameters: Sequence[Param] = ()
    media_type: str = "application/json"
    tags: Sequence[str] = ()
    public: bool = False


_DECLARED: weakref.WeakKeyDictionary[Any, list[Declared]] = weakref.WeakKeyDictionary()


def declared(mcp: QuickMCP) -> tuple[Declared, ...]:
    """Every route ``mcp`` declared through ``route``, in order."""
    return tuple(_DECLARED.get(mcp, ()))


def route(
    mcp: QuickMCP,
    method: str,
    path: str,
    *,
    body: Any = None,
    response: Any = None,
    errors: Mapping[int, str] | None = None,
    parameters: Sequence[Param] = (),
    media_type: str = "application/json",
    tags: Sequence[str] = (),
    public: bool = False,
) -> Callable[[Handler], Handler]:
    """Serves the decorated function at ``path`` and records what it declares.

    A handler that raises ``NotImplementedError`` answers ``501`` with an ``Error``
    body. That mapping is the skeleton's, and goes with the last blank.
    """

    def decorate(fn: Handler) -> Handler:
        _DECLARED.setdefault(mcp, []).append(
            Declared(
                method=method,
                path=path,
                operation_id=fn.__name__,
                body=body,
                response=response,
                errors=dict(errors or {}),
                parameters=tuple(parameters),
                media_type=media_type,
                tags=tuple(tags),
                public=public,
            )
        )

        async def serve(request: Request) -> Response:
            try:
                return await fn(request)
            except NotImplementedError as blank:
                return JSONResponse(
                    Error(error="not_implemented", detail=str(blank)).model_dump(),
                    status_code=501,
                )

        serve.__name__, serve.__doc__ = fn.__name__, fn.__doc__
        mcp.custom_route(path, methods=[method])(serve)
        return fn

    return decorate


async def resolve(mcp: QuickMCP, key: type[T]) -> T:
    """What ``Inject[key]`` would hand a tool, for code that isn't a tool.

    A route handler runs outside an MCP call, and a backend's class is only known
    once the config is read, so neither can take ``Inject[T]``. kubed-mcp has no
    public way to ask its container for a type, so this reads ``mcp._container``:
    the one place Hotline touches it. Singletons only: outside a call nothing ends a
    transient.

    It becomes ``await mcp.resolve(T)`` (kubed-mcp DI-18, kubed-io/quick-mcp#110).
    """
    return await mcp._container.resolve(key)
