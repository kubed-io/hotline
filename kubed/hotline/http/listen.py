"""The listen socket (HTTP-8, MCP-43): ``/inbox/listen/{tenant}/{grant}``.

Outside sign-in (AUTH-2): a harness's monitor takes a URL and no headers, so the
one-use grant is the socket's proof. The route takes the grant, accepts, and hands
its sends to ``Listening.listen``; it holds no rules. It logs only types: no line
quotes a path, a grant or a reason a store gave.
"""

from __future__ import annotations

import logging
from contextlib import suppress
from typing import TYPE_CHECKING

import anyio
from starlette.websockets import WebSocket, WebSocketDisconnect

from ..domain import ListenGrant
from ..hub import Listening
from ..hub.listening import EXPIRED, Ended, failed, stopping, time_up

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

log = logging.getLogger(__name__)

PATH = "/inbox/listen/{tenant}/{grant}"
# The WebSocket close codes MCP-43 names.
UNKNOWN_GRANT = 4001
GOING_AWAY = 1001
INTERNAL_ERROR = 1011
TIME_IS_UP = 4002


def register(mcp: QuickMCP) -> None:
    async def listen_socket(websocket: WebSocket) -> None:
        """Takes the grant, then listens until either end closes. A grant unknown,
        used or expired is accepted and closed ``4001``; a store that fails at the
        take is ``1011``, with no prefix, since no grant was read."""
        listening = await mcp.resolve(Listening)
        params = websocket.path_params
        try:
            grant = await listening.take(params["tenant"], params["grant"])
        except Exception as exc:  # noqa: BLE001 - closed below, by its type alone
            log.warning("a listen socket's grant wasn't read (%s)", type(exc).__name__)
            await websocket.accept()
            await websocket.close(INTERNAL_ERROR, failed(None))
            return
        await websocket.accept()
        if grant is None:
            await websocket.close(UNKNOWN_GRANT, EXPIRED)
            return
        await _listened(websocket, listening, grant)

    mcp.websocket_route(PATH, listen_socket, public=True)


async def _listened(
    websocket: WebSocket, listening: Listening, grant: ListenGrant
) -> None:
    """The listen and a reader of the client, in one task group: whichever ends
    first ends the other. The client leaving ends it quietly; otherwise Hotline
    closes the socket and returns at once, waiting for no disconnect."""
    closing: list[tuple[int, str]] = []

    async def listen() -> None:
        try:
            ended = await listening.listen(grant, websocket.send_text)
        except WebSocketDisconnect:
            pass  # a send to a client that has gone
        except Exception as exc:  # noqa: BLE001 - closed below, by its type alone
            log.warning("a listen socket failed (%s)", type(exc).__name__)
            closing.append((INTERNAL_ERROR, failed(grant.prefix)))
        else:
            if ended is Ended.STOPPED:
                closing.append((GOING_AWAY, stopping(grant.prefix)))
            elif ended is Ended.TIME_UP:
                closing.append((TIME_IS_UP, time_up(grant.prefix)))
        group.cancel_scope.cancel()

    async def read() -> None:
        with suppress(WebSocketDisconnect, RuntimeError):
            while (await websocket.receive())["type"] != "websocket.disconnect":
                pass
        group.cancel_scope.cancel()

    async with anyio.create_task_group() as group:
        group.start_soon(listen)
        group.start_soon(read)
    if closing:
        with suppress(WebSocketDisconnect, RuntimeError, OSError):
            await websocket.close(*closing[0])
