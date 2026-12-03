"""The server's instructions, written for the caller that asked (MCP-20)."""

from __future__ import annotations

from typing import Any

from ..caller import caller_of


def instructions(_delivery: Any) -> str | None:
    """Under 800 characters: who the caller is to Hotline, and the two tools to use."""
    caller = caller_of()
    # TODO(kubed-io/hotline#6): MCP-20, the final text.
    return (
        f"Hotline routes messages to other agents. You are '{caller.agent}'. "
        "Call list_agents to see who you can reach, then send_message."
    )
