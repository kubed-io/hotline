"""``Turns`` on a lazy Docket, and the tasks component's wiring (CFG-5)."""

from __future__ import annotations

from typing import Any

import kubed.mcp.tasks
import pytest
from kubed.mcp.tasks import Docket, TasksComponent

from kubed.hotline.caller import carried
from kubed.hotline.components import TasksComponent as HotlineTasks
from kubed.hotline.domain import DEFAULT_TENANT
from kubed.hotline.hub import Hub, Turns
from kubed.hotline.hub.records import cancel_topic
from kubed.hotline.hub.turns import queued_key
from kubed.hotline.hub.work import WORK, stop_hub
from kubed.hotline.main import components, create_app
from tests.fakes import FakeDocket

pytestmark = pytest.mark.unit


async def test_enqueue_adds_the_turn_under_its_key(mcp) -> None:
    fake = FakeDocket()
    mcp.override(Docket, fake)
    turns = await mcp.resolve(Turns)
    assert await turns.enqueue(DEFAULT_TENANT, "tsk_1", 2) == "t:default:turn:tsk_1:2"
    assert fake.added == [("t:default:turn:tsk_1:2", (DEFAULT_TENANT, "tsk_1", 2))]


def test_queued_key_carries_the_tenant() -> None:
    assert queued_key("work", "tsk_1", 2) == "t:work:queued:tsk_1:2"


async def test_cancel_cancels_the_key(mcp) -> None:
    fake = FakeDocket()
    mcp.override(Docket, fake)
    await (await mcp.resolve(Turns)).cancel("turn:tsk_1:2")
    assert fake.cancelled == ["turn:tsk_1:2"]


async def test_turns_and_the_hub_resolve_outside_serving(mcp, http) -> None:
    assert isinstance(await mcp.resolve(Hub), Hub)
    assert (await http.get("/health")).status_code == 200


def test_the_tasks_component_is_wired(monkeypatch: pytest.MonkeyPatch) -> None:
    ours = [part for part in components() if isinstance(part, HotlineTasks)]
    assert len(ours) == 1
    assert isinstance(components()[-1], HotlineTasks), "last: visibility before carry"
    made: list[TasksComponent] = []

    class Spy(TasksComponent):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            made.append(self)

    monkeypatch.setattr(kubed.mcp.tasks, "TasksComponent", Spy)
    create_app({})
    assert len(made) == 1
    assert made[0]._concurrency == 256
    assert made[0]._work == WORK
    assert made[0]._before_drain == (stop_hub,)
    assert made[0]._carry is carried


def test_cancel_topic() -> None:
    assert cancel_topic(DEFAULT_TENANT, "tsk_1") == "t:default:cancel:task:tsk_1"
