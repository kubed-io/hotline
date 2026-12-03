"""The names Hotline goes by. Imports nothing heavy, so anything may import it."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

SERVER_NAME = "hotline"
DISTRIBUTION = "kubed-hotline"
# Hotline's own request headers are ``Hotline-*`` (MCP-1), through
# ``QuickMCP(header_prefix=...)``.
HEADER_PREFIX = "Hotline"


def package_version() -> str:
    """The installed distribution's version, or a placeholder in a bare checkout."""
    try:
        return version(DISTRIBUTION)
    except PackageNotFoundError:
        return "0.0.0.dev0"
