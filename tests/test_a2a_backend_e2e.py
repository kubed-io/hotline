"""The `a2a` backend end to end: the real composition, its lifespan and Docket
worker, and the real backend speaking to ``A2AMock``. Nothing inside Hotline is
faked."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kubed.hotline.domain import TaskState
from kubed.hotline.main import create_app
from tests.mock_a2a import FOO, KAGENT, A2AMock
from tests.served import ENDS, config, serving
from tests.test_backend_a2a_tasks import task

pytestmark = pytest.mark.unit


def kagent(store: dict[str, Any]) -> dict[str, Any]:
    """An app's config whose one agent is ``kagent/foo`` on the ``a2a`` backend."""
    return {**config(store), "backends": [KAGENT], "agents": [FOO]}


async def sent(store: dict[str, Any], mock: A2AMock) -> dict[str, Any]:
    """One path B ``send_message`` to ``kagent/foo``, served until every turn has
    drained: its view."""
    app = create_app(kagent(store))
    arguments = {"to": "kagent/foo", "message": "check the pods", "wait_seconds": ENDS}
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            result = await client.call_tool("send_message", arguments)
    return result.structured_content


async def test_after_auth_required_the_remote_gets_one_cancel_from_the_hub(
    engine,
) -> None:
    """The remote task is still open, and the backend sends no cancel of its own:
    the hub's cancel after the failed turn is the one (BCK-16, BCK-26)."""
    mock = A2AMock()
    mock.answers["SendMessage"] = [task("AUTH_REQUIRED")]
    mock.answers["CancelTask"] = [{"result": task("CANCELED")["result"]["task"]}]
    view = await sent(engine, mock)
    assert view["state"] == TaskState.FAILED
    assert [(s.method, s.params.get("id")) for s in mock.seen] == [
        ("SendMessage", None),
        ("CancelTask", "rt-1"),
    ]


async def test_after_a_remote_failed_it_gets_none(engine) -> None:
    mock = A2AMock()
    mock.answers["SendMessage"] = [task("FAILED", "out of memory")]
    view = await sent(engine, mock)
    assert view["state"] == TaskState.FAILED
    assert [s.method for s in mock.seen] == ["SendMessage"]
