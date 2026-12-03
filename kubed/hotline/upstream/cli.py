"""``Cli``: the entry point, as kubed-mcp's ``Cli`` will be called (CLI-2).

``Cli(prog, build=..., sections=..., components=...)`` is a callable that reads argv
and the environment, runs one command and returns an exit code. A console script
points at the object. Here: ``serve`` (the default), ``schema``, ``--help`` and
``--version``; a config error is ``<prog>: <message>`` on stderr and exit 2.

Not here, and kubed-mcp's when it ships: ``check``, component commands, logging
set-up before the build, ``Refused`` and its exit codes (CLI-4, CLI-5, CLI-7).
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from kubed.mcp import Component, LoadedConfig, config_schema, load_config
from pydantic import BaseModel

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

COMMANDS = ("serve", "schema")


class Cli:
    def __init__(
        self,
        prog: str,
        *,
        build: Callable[[LoadedConfig], QuickMCP],
        sections: Iterable[type[BaseModel]] = (),
        components: Sequence[Component] = (),
        version: Callable[[], str] | None = None,
    ) -> None:
        self.prog = prog
        self._build = build
        self._sections = tuple(sections)
        self._components = tuple(components)
        # Stand-in only: kubed-mcp reads the version from the server's distribution.
        self._version = version

    def schema(self) -> dict[str, Any]:
        """The composed config's JSON Schema, the components' sections included."""
        owned = [c.section for c in self._components if c.section is not None]
        return config_schema(*owned, *self._sections)

    def __call__(
        self,
        argv: Sequence[str] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> int:
        tokens = list(sys.argv[1:] if argv is None else argv)
        environ = os.environ if environ is None else environ
        ahead = tokens[: tokens.index("--")] if "--" in tokens else tokens
        if "-h" in ahead or "--help" in ahead:
            print(self._help())
            return 0
        if "--version" in ahead:
            print(f"{self.prog} {self._version() if self._version else '0.0.0'}")
            return 0
        command = "serve"
        if tokens and tokens[0] in COMMANDS:
            command, tokens = tokens[0], tokens[1:]
        if command == "schema":
            if tokens:
                print(f"{self.prog}: schema takes no arguments", file=sys.stderr)
                return 2
            print(json.dumps(self.schema(), indent=2))
            return 0
        try:
            loaded = load_config(
                sections=self._sections,
                components=self._components,
                argv=tokens,
                environ=environ,
            )
            server = self._build(loaded)
        except ValueError as error:
            for line in str(error).splitlines():
                print(f"{self.prog}: {line}", file=sys.stderr)
            return 2
        server.run(uvicorn_config={"log_config": None})
        return 0

    def _help(self) -> str:
        lines = [
            f"usage: {self.prog} [serve|schema] [--config-file PATH] "
            "[--<item> VALUE ...]",
            "  --config-file PATH  (env CONFIG_FILE)  The YAML config file.",
        ]
        published = self.schema()
        levels = [published.get("properties", {})]
        for prop in levels[0].values():
            ref = prop.get("$ref")
            if ref:
                section = published["$defs"][ref.rsplit("/", 1)[-1]]
                levels.append(section.get("properties", {}))
        for props in levels:
            for prop in props.values():
                if "arg" in prop:
                    lines.append(
                        f"  {prop['arg']}  (env {prop.get('env', '')})  "
                        f"{prop.get('description', '')}"
                    )
        return "\n".join(lines)
