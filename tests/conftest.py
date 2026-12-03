"""Shared fixtures: a server built from a config given in code."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest

from kubed.hotline.main import create_app

AGENTS: list[dict[str, Any]] = [
    {
        "name": "assistant",
        "description": "A general assistant.",
        "kind": "openai_responses",
        "url": "http://agents.example.com/v1/responses",
    },
    {
        "name": "reviewer",
        "description": "Reviews pull requests.",
        "kind": "openai_responses",
        "url": "http://agents.example.com/reviewer/responses",
        "enabled": False,
    },
]


@pytest.fixture
def mcp():
    return create_app({"agents": AGENTS})


@pytest.fixture
async def http(mcp) -> AsyncIterator[httpx2.AsyncClient]:
    transport = httpx2.ASGITransport(app=mcp.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
