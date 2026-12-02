"""Entry point for the ``hotline`` console script."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from collections.abc import Sequence

from .app import create_app, package_version

THIRD_PARTY_LOGGERS = (
    "fastmcp",
    "mcp",
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
)


def configure_logging(level: str) -> None:
    """Configure one stderr handler and format across hotline and its libraries."""
    handler = logging.StreamHandler(sys.stderr)
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%dT%H:%M:%SZ"
    )
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for name in THIRD_PARTY_LOGGERS:
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
        logger.setLevel(logging.NOTSET)


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser, with environment defaults."""
    parser = argparse.ArgumentParser(
        prog="hotline",
        description="Run the hotline A2A and MCP hub.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {package_version()}",
    )
    parser.add_argument(
        "--transport",
        default=os.environ.get("TRANSPORT", "http"),
        choices=("http", "stdio"),
        help="MCP transport to serve (env: TRANSPORT, default: http).",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("HOST", "0.0.0.0"),
        help="Bind host for HTTP transport (env: HOST, default: 0.0.0.0).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT", "8000")),
        help="Bind port for HTTP transport (env: PORT, default: 8000).",
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("LOG_LEVEL", "INFO"),
        choices=("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"),
        help="Logging verbosity (env: LOG_LEVEL, default: INFO).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    """Entry point for the ``hotline`` console script."""
    args = build_parser().parse_args(argv)
    configure_logging(args.log_level)
    app = create_app()
    if args.transport == "stdio":
        app.server.run(transport="stdio")
    else:
        app.server.run(
            transport="http",
            host=args.host,
            port=args.port,
            uvicorn_config={"log_config": None},
        )


if __name__ == "__main__":
    main()
