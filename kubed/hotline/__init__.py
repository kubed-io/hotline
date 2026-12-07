"""kubed.hotline: an A2A and MCP hub, built on kubed-mcp.

Importing the package loads no FastMCP. The entry point is ``kubed.hotline.main``.
"""

from __future__ import annotations

from .names import package_version

__version__ = package_version()

__all__ = ["__version__"]
