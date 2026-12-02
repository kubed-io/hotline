"""The hotline MCP server, built by ``QuickMCP``.

Bootstrap implementation: exposes a single ``hello-world`` tool and a ``/health``
HTTP probe so packaging, container builds, CI, wiki generation and releases can be
verified end to end before A2A routing and backend adapters land.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

from kubed.mcp import QuickMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

SERVER_NAME = "hotline"


def package_version() -> str:
    """Installed distribution version, or a dev placeholder in an uninstalled tree."""
    try:
        return version("kubed-hotline")
    except PackageNotFoundError:
        return "0.0.0.dev0"


def create_app() -> QuickMCP:
    """Build the ``hotline`` ``QuickMCP`` server, ready to ``run()``."""
    ver = package_version()
    mcp = QuickMCP(SERVER_NAME, version=ver)

    @mcp.tool(name="hello-world")
    def hello_world(name: str = "world") -> str:
        """Greet a caller to prove the hotline MCP surface is reachable."""
        return f"Hello, {name}!"

    @mcp.custom_route("/health", methods=["GET"])
    async def health(_request: Request) -> JSONResponse:
        """Readiness probe for kubelet and operators."""
        return JSONResponse({"status": "ok", "service": SERVER_NAME, "version": ver})

    return mcp
