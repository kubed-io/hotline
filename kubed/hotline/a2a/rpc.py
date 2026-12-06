"""The JSON-RPC endpoint's one entry (A2A-3 to A2A-15)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import Response

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP


async def serve(mcp: QuickMCP, request: Request, agent: str) -> Response:
    """Answers a JSON-RPC request for the agent at the address ``agent``."""
    raise NotImplementedError("A2A-3, A2A-4, A2A-7 to A2A-15: kubed-io/hotline#7")
