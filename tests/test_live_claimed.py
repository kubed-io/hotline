"""A claimed namespace has no inbox (MAIL-42): an app whose source claims ``cat``."""

from __future__ import annotations

import pytest

from kubed.hotline.backends import BackendRegistry
from kubed.hotline.backends.live import LiveAgent, LiveSource, LiveSources
from kubed.hotline.caller import Caller
from kubed.hotline.domain import DEFAULT_TENANT as T
from kubed.hotline.domain import Selection, SendRequest, TaskState, UnknownAgent
from kubed.hotline.hub import Directory, Hub, Inboxes
from kubed.hotline.hub.records import InboxRecords, TaskRecords
from tests.fakes import new_task

pytestmark = pytest.mark.unit

ALICE = "cat/alice@aaaaaaaaaaaaaaaa.claude"
EVERY_NAME = Selection.parse("*/*")


@pytest.fixture
def app(state):
    app = state()
    app.override(LiveSources, LiveSources((LiveSource("cat", "cat", None, ()),)))
    return app


async def test_a_request_named_there_touches_no_inbox(app, hub: Hub) -> None:
    await hub.touch(T, Caller(agent=ALICE, tenant=T))
    assert not await (await app.resolve(Inboxes)).exists(T, ALICE)


async def test_an_older_inbox_there_is_reached_no_more(state, app) -> None:
    await (await state().resolve(InboxRecords)).touch(T, ALICE)
    directory = await app.resolve(Directory)
    cards = await directory.cards(T, status="all", scope=EVERY_NAME)
    assert not [c for c in cards if c.namespace == "cat"]
    chosen = await directory.select(T, EVERY_NAME)
    assert not [t for t in chosen if t.card.namespace == "cat"]
    with pytest.raises(UnknownAgent):
        await directory.require(T, "cat/alice", scope=EVERY_NAME)


async def test_an_unknown_name_there_is_refused_not_mailed(
    state, app, hub: Hub
) -> None:
    await (await state().resolve(InboxRecords)).touch(T, "cat/nobody")
    with pytest.raises(UnknownAgent):
        await hub.accept(T, "default/bob", SendRequest(to="cat/nobody", message="hi"))
    assert await (await app.resolve(TaskRecords)).inbox_mail(T, "cat/nobody") == []


async def test_no_outcome_is_mailed_to_a_caller_there(app, hub: Hub) -> None:
    sent = await new_task(hub, caller=ALICE)
    await hub.returned(T, ALICE, sent)
    records = await app.resolve(TaskRecords)
    await records.update(
        T,
        sent.task_id,
        lambda old: old.model_copy(update={"state": TaskState.COMPLETED}),
    )
    assert await records.outcomes(T, ALICE) == []


async def test_the_unknown_refusal_names_at_most_20_live_agents(app, hub: Hub) -> None:
    """MCP-9, BCK-39: every configured agent, then 20 live ones in set order, then
    how many more."""
    names = [f"a{i:02}" for i in range(24, -1, -1)]  # a24 first: set order, not sorted
    (await app.resolve(BackendRegistry)).replace_live(
        "cat", [LiveAgent(name=name, backend="main") for name in names]
    )
    with pytest.raises(UnknownAgent) as refused:
        await hub.accept(T, "default/bob", SendRequest(to="nobody", message="hi"))
    live = ", ".join(f"cat/a{i:02}" for i in range(24, 4, -1))
    assert str(refused.value) == (
        f"Unknown agent 'nobody'. Available agents: assistant, {live} and 5 more. "
        "Chats' inboxes take mail too. Read a2a://agents/_index.md to see them all."
    )
