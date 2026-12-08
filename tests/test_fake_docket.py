"""The test Docket's timers: ``when`` is recorded, ``fire`` runs once, ``cancel`` forgets."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from tests.fakes import FakeDocket


async def test_add_records_when_and_fire_runs_the_timer_once() -> None:
    docket = FakeDocket()
    ran: list[tuple] = []

    async def expire(*args: str) -> None:
        ran.append(args)

    when = datetime(2026, 12, 7, tzinfo=UTC)
    await docket.add(expire, when=when, key="expire:t1")("t1", "box")
    assert docket.whens["expire:t1"] == when
    assert docket.added == [("expire:t1", ("t1", "box"))]
    assert ran == []
    await docket.fire("expire:t1")
    assert ran == [("t1", "box")]
    assert "expire:t1" not in docket.timers
    assert "expire:t1" not in docket.whens


async def test_cancel_removes_a_scheduled_timer_and_records_it() -> None:
    docket = FakeDocket()

    async def expire() -> None:
        raise AssertionError("cancelled")

    await docket.add(expire, when=datetime.now(UTC), key="expire:t2")()
    await docket.cancel("expire:t2")
    assert docket.cancelled == ["expire:t2"]
    assert docket.timers == {}


async def test_fire_of_an_unknown_key_says_what_is_scheduled() -> None:
    docket = FakeDocket()

    async def expire() -> None: ...

    await docket.add(expire, when=datetime.now(UTC), key="expire:t3")()
    with pytest.raises(KeyError, match=r"no timer under 'expire:t9'.*expire:t3"):
        await docket.fire("expire:t9")


async def test_add_under_a_key_that_exists_keeps_the_first_timer_and_replace_replaces() -> (
    None
):
    """pydocket 0.33.2: ``add`` of a scheduled key is ignored (ALREADY_SCHEDULED)."""
    docket = FakeDocket()
    first_when = datetime(2026, 12, 7, tzinfo=UTC)
    second_when = datetime(2026, 12, 8, tzinfo=UTC)

    async def expire(*args: str) -> None: ...

    await docket.add(expire, when=first_when, key="expire:t4")("t4", "a")
    await docket.add(expire, when=second_when, key="expire:t4")("t4", "b")
    assert docket.timers["expire:t4"][1] == ("t4", "a")
    assert docket.whens["expire:t4"] == first_when
    await docket.replace(expire, second_when, "expire:t4")("t4", "c")
    assert docket.timers["expire:t4"][1] == ("t4", "c")
    assert docket.whens["expire:t4"] == second_when
