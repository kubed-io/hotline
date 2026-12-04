"""The hotline MCP server, built by ``QuickMCP``.

Bootstrap implementation: exposes a single ``hello-world`` tool so packaging,
container builds, CI, wiki generation and releases can be verified end to end before
A2A routing and backend adapters land. The probes (``/started``, ``/health``,
``/ready``) and the CLI come from kubed-mcp, not from this module.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

from kubed.mcp import LoadedConfig, QuickMCP

SERVER_NAME = "hotline"
DISTRIBUTION = "kubed-hotline"


def package_version() -> str:
    """Installed distribution version, or a dev placeholder in an uninstalled tree."""
    try:
        return version(DISTRIBUTION)
    except PackageNotFoundError:
        return "0.0.0.dev0"


def create_app(loaded: LoadedConfig | None = None) -> QuickMCP:
    """Build the ``hotline`` ``QuickMCP`` server, ready to ``run()``.

    ``loaded`` is an already-resolved configuration; without it the server reads its
    configuration from the process environment only (``os.environ``), never
    from ``sys.argv``.
    """
    ver = package_version()
    mcp = QuickMCP(SERVER_NAME, loaded=loaded, version=ver, distribution=DISTRIBUTION)

    @mcp.tool(name="hello-world")
    def hello_world(name: str = "world") -> str:
        """Greet a caller to prove the hotline MCP surface is reachable."""
        return f"Hello, {name}!"

    return mcp
