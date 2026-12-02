"""kubed.hotline: A2A and MCP hub built on kubed-mcp."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

from .app import create_app

try:
    __version__ = version("kubed-hotline")
except PackageNotFoundError:
    __version__ = "0.0.0.dev0"

__all__ = ["__version__", "create_app"]
