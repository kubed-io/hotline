"""The record of a live source's set (STA-20, BCK-39)."""

from __future__ import annotations

import asyncio

import pytest
from kubed.mcp.bus import Bus

from kubed.hotline.backends.live import LiveAgent
from kubed.hotline.hub import LiveRecords
from kubed.hotline.hub.records import live_agents_key, live_agents_topic
from tests.fakes import seconds_left


def agent(name: str) -> LiveAgent:
    return LiveAgent(name=name, backend="llm")


@pytest.fixture
async def live(app) -> LiveRecords:
    return await app.resolve(LiveRecords)


def names(agents: tuple[LiveAgent, ...]) -> list[str]:
    return [a.name for a in agents]


async def test_a_set_is_replaced_whole_and_read(live: LiveRecords) -> None:
    assert await live.read("cat") == ()
    assert await live.replace("cat", [agent("a"), agent("b")]) is True
    assert names(await live.read("cat")) == ["a", "b"]
    assert await live.replace("cat", [agent("c")]) is True
    assert await live.read("cat") == (agent("c"),)


async def test_the_record_has_no_expiry(app, live: LiveRecords) -> None:
    await live.replace("cat", [agent("a")])
    assert await seconds_left(app, "l:cat:agents") == -1


async def test_a_set_over_live_max_is_refused_whole(live: LiveRecords) -> None:
    assert await live.replace("cat", [agent(f"y{i}") for i in range(500)]) is True
    assert len(await live.read("cat")) == 500
    await live.replace("cat", [agent("a")])
    with pytest.raises(ValueError):
        await live.replace("cat", [agent(f"x{i}") for i in range(501)])
    assert names(await live.read("cat")) == ["a"]


async def test_a_name_twice_is_refused_whole(live: LiveRecords) -> None:
    await live.replace("cat", [agent("a")])
    with pytest.raises(ValueError):
        await live.replace("cat", [agent("b"), agent("b")])
    assert names(await live.read("cat")) == ["a"]


async def test_a_write_notifies_once_and_a_repeat_not_at_all(
    app, live: LiveRecords
) -> None:
    bus = await app.resolve(Bus)
    async with bus.listen("changed:l:cat:agents") as heard:
        assert await live.replace("cat", [agent("a")]) is True
        async with asyncio.timeout(2):
            await heard.__anext__()
        assert await live.replace("cat", [agent("a")]) is False
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.2):
                await heard.__anext__()


def test_a_source_that_is_not_a_slug_has_no_key() -> None:
    assert live_agents_key("cat") == "l:cat:agents"
    assert live_agents_topic("cat") == "changed:l:cat:agents"
    with pytest.raises(ValueError):
        live_agents_key("a:b")
