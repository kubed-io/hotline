"""The entry point: Hotline's components, handed to kubed-mcp.

This file is the whole composition. ``components()`` is what the server is made of,
``build`` makes the server from a loaded config, and ``cli`` is the console script.
The command word, ``--help``, loading the config, the exit codes and ``run()`` are
kubed-mcp's (``upstream.cli`` until its ``Cli`` ships).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from kubed.mcp import Component, LoadedConfig, load_config

from .components import (
    A2AComponent,
    BackendsComponent,
    HttpComponent,
    HubComponent,
    McpComponent,
)
from .config import SECTIONS
from .names import HEADER_PREFIX, SERVER_NAME, package_version
from .upstream.cli import Cli
from .upstream.health import Health

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP


def components() -> tuple[Component, ...]:
    """New instances each call: one load builds one server."""
    own = (
        BackendsComponent(),
        HubComponent(),
        McpComponent(),
        A2AComponent(),
        HttpComponent(),
    )
    # kubed-mcp's health built-in sees every component by itself. Until it ships,
    # the stand-in is told which ones report.
    return (*own, Health(own, version=package_version()))


def build(loaded: LoadedConfig) -> QuickMCP:
    """The server over a loaded config. Everything else is the components'."""
    from kubed.mcp import QuickMCP

    return QuickMCP(
        SERVER_NAME,
        loaded=loaded,
        header_prefix=HEADER_PREFIX,
        version=package_version(),
    )


def create_app(config: Mapping[str, Any] | None = None) -> QuickMCP:
    """A server from ``config`` alone, for tests and generators: no file, env var
    or flag is read."""
    return build(
        load_config(sections=SECTIONS, components=components(), config=config or {})
    )


cli = Cli(
    SERVER_NAME,
    build=build,
    sections=SECTIONS,
    components=components(),
    version=package_version,
)
