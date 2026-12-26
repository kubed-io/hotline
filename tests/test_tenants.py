"""A tenant is a slug, and one function formats its keys (TNT-1, TNT-2, TNT-3)."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import pytest
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import ToolError

from kubed.hotline.backends import BackendTask
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    ContextNotFound,
    ContextRecord,
    InvalidRequest,
    Registration,
    SendRequest,
    TaskNotFound,
    TaskQuery,
    TaskState,
    UnknownAgent,
    tenant_key,
    tenant_slug,
    utc_now,
)
from kubed.hotline.domain.members import SLUG
from kubed.hotline.hub import Mail, Members, TaskRecords
from kubed.hotline.hub.hub import SERVER_STOPPED
from kubed.hotline.hub.turns import turn_key
from tests.fakes import CALLER, Scripted, completed, until, wire
from tests.test_visibility import over_http

pytestmark = pytest.mark.unit

GOOD = ["work", "a", "acme-2", "0", "a" * 64, "default"]
BAD = ["", "Work", "a:b", "a b", "-a", "a-", "a" * 65, "a/b", "a\n", "a_b"]


@pytest.mark.parametrize("value", GOOD)
def test_tenant_slug_accepts_slugs(value: str) -> None:
    assert tenant_slug(value) == value


@pytest.mark.parametrize("value", BAD)
def test_tenant_slug_refuses_the_rest(value: str) -> None:
    with pytest.raises(InvalidRequest) as refused:
        tenant_slug(value)
    text = str(refused.value)
    assert text == (
        "Hotline-Tenant must be a slug: lowercase letters, digits and hyphens, "
        "at most 64 characters."
    )
    assert value.strip() == "" or value not in text


def test_the_tenant_pattern_is_the_slug_pattern() -> None:
    for value in GOOD + BAD:
        valid = re.fullmatch(SLUG, value) is not None
        try:
            tenant_slug(value)
            accepted = True
        except InvalidRequest:
            accepted = False
        assert accepted == valid, value


def test_tenant_key_is_the_only_formatter() -> None:
    assert tenant_key("work", "task:x") == "t:work:task:x"
    assert tenant_key(DEFAULT_TENANT, "idx:members") == "t:default:idx:members"
    for bad in ["", "a:b", "A", "a" * 65]:
        with pytest.raises(ValueError):
            tenant_key(bad, "task:x")


def test_only_tenant_key_formats_a_tenant_segment() -> None:
    from pathlib import Path

    import kubed.hotline.domain.tenant as tenant_module

    root = Path(tenant_module.__file__).parents[2]
    own = Path(tenant_module.__file__).resolve()
    hits = [
        str(p)
        for p in root.rglob("*.py")
        if p.resolve() != own and "t:{" in p.read_text()
    ]
    assert hits == []


def test_over_stdio_the_tenant_is_the_processs_slug_and_a_bad_one_is_refused(
    monkeypatch,
) -> None:
    from kubed.hotline.caller import caller_of, tenant_of

    monkeypatch.delenv("HOTLINE_TENANT", raising=False)
    assert caller_of().tenant == tenant_of() == DEFAULT_TENANT
    monkeypatch.setenv("HOTLINE_TENANT", "work")
    assert caller_of().tenant == tenant_of() == "work"
    for bad in ("Work", "a:b"):
        monkeypatch.setenv("HOTLINE_TENANT", bad)
        for read in (caller_of, tenant_of):
            with pytest.raises(InvalidRequest, match="HOTLINE_TENANT") as refused:
                read()
            assert bad not in str(refused.value)
    for unset in ("", "  "):
        monkeypatch.setenv("HOTLINE_TENANT", unset)
        assert caller_of().tenant == tenant_of() == DEFAULT_TENANT


def test_a_request_never_reads_the_processs_tenant(monkeypatch) -> None:
    from kubed.hotline.caller import caller_of
    from tests.test_caller import _request

    monkeypatch.setenv("HOTLINE_TENANT", "work")
    monkeypatch.setenv("HOTLINE_AGENT", "ops/cron")
    assert caller_of(_request()).tenant == DEFAULT_TENANT
    assert caller_of(_request({"Hotline-Tenant": "acme"})).tenant == "acme"
    assert caller_of(_request()).agent == "default/anonymous"
    assert caller_of(_request({"Hotline-Agent": "bob"})).agent == "default/bob"


def test_the_processs_name_is_the_caller_off_http(monkeypatch) -> None:
    from kubed.hotline.caller import caller_of

    monkeypatch.delenv("HOTLINE_AGENT", raising=False)
    assert caller_of().agent == "default/anonymous"
    assert not caller_of().named
    for unset in ("", "  "):
        monkeypatch.setenv("HOTLINE_AGENT", unset)
        assert caller_of().agent == "default/anonymous"
        assert not caller_of().named
    monkeypatch.setenv("HOTLINE_AGENT", "ops/cron")
    assert caller_of().agent == "ops/cron"
    assert caller_of().named
    monkeypatch.setenv("HOTLINE_AGENT", "cron")
    assert caller_of().agent == "default/cron"
    for bad in ("Bad Name", "a:b"):
        monkeypatch.setenv("HOTLINE_AGENT", bad)
        with pytest.raises(InvalidRequest, match="HOTLINE_AGENT") as refused:
            caller_of()
        assert bad not in str(refused.value)


def test_nothing_below_the_doors_reads_every_agent_but_the_registry() -> None:
    """The directory, the members and A2A ask ``agents_in(tenant)`` (TNT-5)."""
    from pathlib import Path

    import kubed.hotline.domain.tenant as tenant_module

    root = Path(tenant_module.__file__).parents[2]
    hits = [
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if p.name != "registry.py" and re.search(r"backends\.agents\b", p.read_text())
    ]
    assert hits == []


# Tasks, contexts, mail and the worker live in a tenant (TNT-4, TNT-15, MCP-29, MAIL-23).

ENDS = 5.0
WORK, PERSONAL = "work", "personal"


def ask(to: str = "assistant", message: str = "hi", **fields: Any) -> SendRequest:
    return SendRequest(to=to, message=message, **fields)


class Cursors(Scripted):
    """``Scripted`` that remembers the cursor each send found on its task."""

    def __init__(self, results: list[Any]) -> None:
        super().__init__(results)
        self.cursors: list[Any] = []

    async def send(self, agent: Any, task: BackendTask, text: str, **kw: Any) -> Any:
        self.cursors.append(task.backend_state.get("cursor"))
        return await super().send(agent, task, text, **kw)


@pytest.fixture
def scripted() -> Cursors:
    return Cursors([])


@pytest.fixture
async def mail(app) -> Mail:
    return await app.resolve(Mail)


@pytest.fixture
async def service(app) -> Members:
    return await app.resolve(Members)


async def join(service: Members, tenant: str, name: str = "bob") -> str:
    joined = await service.register(tenant, Registration(namespace="ops", name=name))
    return joined.member_key


# Tasks.


async def test_a_send_in_one_tenant_is_invisible_in_the_other(hub) -> None:
    made = await hub.accept(WORK, "alice", ask())
    task_id = made.record.task_id
    unknown = "Task 'tsk_nope' not found."
    for call in (
        hub.get(PERSONAL, "alice", task_id),
        hub.wait(PERSONAL, "alice", task_id, timeout=0),
        hub.cancel(PERSONAL, "alice", task_id),
    ):
        with pytest.raises(TaskNotFound) as refused:
            await call
        assert str(refused.value) == unknown.replace("tsk_nope", task_id)
    page = await hub.list_tasks(PERSONAL, "alice", TaskQuery(agent="assistant"))
    assert page.tasks == []
    assert (await hub.get(WORK, "alice", task_id)).task_id == task_id
    page = await hub.list_tasks(WORK, "alice", TaskQuery(agent="assistant"))
    assert [t.task_id for t in page.tasks] == [task_id]
    assert (await hub.get(WORK, "alice", task_id)).state == TaskState.SUBMITTED


async def test_the_same_task_id_in_two_tenants_is_two_tasks(hub, records) -> None:
    first = await hub.accept(WORK, "alice", ask(), task_id="tsk_same")
    second = await hub.accept(
        PERSONAL, "alice", ask("assistant", "other"), task_id="tsk_same"
    )
    assert (first.record.tenant, second.record.tenant) == (WORK, PERSONAL)
    assert first.record.context_id != second.record.context_id
    again = await hub.accept(WORK, "alice", ask(), task_id="tsk_same")
    assert again.record.context_id == first.record.context_id
    work = await records.get(WORK, "tsk_same")
    personal = await records.get(PERSONAL, "tsk_same")
    assert work is not None and personal is not None
    assert work.messages[0].parts[0].text == "hi"  # type: ignore[union-attr]
    assert personal.messages[0].parts[0].text == "other"  # type: ignore[union-attr]


async def test_a_context_is_per_tenant(hub, records) -> None:
    made = await hub.accept(WORK, "alice", ask())
    ctx = made.record.context_id
    with pytest.raises(ContextNotFound):
        await hub.accept(PERSONAL, "alice", ask(context_id=ctx))
    # The same id made in personal is a conversation of its own.
    old = made.record.model_copy(
        update={"tenant": PERSONAL, "state": TaskState.COMPLETED, "task_id": "tsk_p"}
    )
    await records.create(old)
    await records.put_context(
        PERSONAL,
        "alice",
        "assistant",
        ctx,
        ContextRecord(latest_task_id="tsk_p", updated_at=utc_now()),
    )
    # each tenant takes the next message on its own conversation
    again = await hub.accept(WORK, "alice", ask(context_id=ctx))
    assert again.record.tenant == WORK and again.record.context_id == ctx
    follow = await hub.accept(PERSONAL, "alice", ask(context_id=ctx))
    assert follow.record.tenant == PERSONAL and follow.record.context_id == ctx


async def test_the_backend_cursor_is_per_tenant(hub, records, docket, scripted) -> None:
    scripted.results = [completed(cursor="r1"), completed(), completed()]
    wire(docket, hub)
    first = await hub.send(WORK, "alice", ask(), wait=ENDS)
    assert first.state == TaskState.COMPLETED
    ctx = first.context_id
    ours = await records.context(WORK, "alice", "assistant", ctx)
    assert ours is not None and ours.backend_cursor == "r1"
    assert await records.context(PERSONAL, "alice", "assistant", ctx) is None
    # personal has a conversation under the same id, with no cursor
    await records.create(
        first.model_copy(update={"tenant": PERSONAL, "task_id": "tsk_p"})
    )
    await records.put_context(
        PERSONAL,
        "alice",
        "assistant",
        ctx,
        ContextRecord(latest_task_id="tsk_p", updated_at=utc_now()),
    )
    await hub.send(PERSONAL, "alice", ask(context_id=ctx), wait=ENDS)
    await hub.send(WORK, "alice", ask(context_id=ctx), wait=ENDS)
    assert scripted.cursors == [None, None, "r1"]


async def test_the_unknown_agent_text_lists_only_the_tenants_agents(
    hub, service
) -> None:
    """Another tenant's member is never listed. (A configured agent that lives in
    some tenants only is Task 6's.)"""
    await join(service, WORK, "wmember")
    for tenant in (PERSONAL, WORK):
        with pytest.raises(UnknownAgent) as refused:
            await hub.accept(tenant, "alice", ask("ghost"))
        assert "wmember" not in str(refused.value)
        assert "Available agents: assistant." in str(refused.value)


async def test_a_task_carries_its_tenant(hub, records) -> None:
    made = await hub.accept(WORK, "alice", ask())
    assert made.record.tenant == WORK
    stored = await records.get(WORK, made.record.task_id)
    assert stored is not None and stored.tenant == WORK
    assert await records.get(PERSONAL, made.record.task_id) is None


# Mail, open lists, answers.


async def opened(records, tenant: str) -> list[str]:
    return [r.task_id for r in await records.open_tasks(tenant, "alice", "ops/bob")]


async def test_open_lists_are_per_tenant(hub, records, service) -> None:
    await join(service, WORK)
    await join(service, PERSONAL)
    request = ask("ops/bob")
    w1 = await hub.accept(WORK, "alice", request)
    p1 = await hub.accept(PERSONAL, "alice", request)
    assert w1.record.task_id != p1.record.task_id
    assert await opened(records, WORK) == [w1.record.task_id]
    assert await opened(records, PERSONAL) == [p1.record.task_id]
    w2 = await hub.accept(WORK, "alice", request)
    assert await opened(records, WORK) == [w1.record.task_id, w2.record.task_id]
    assert await opened(records, PERSONAL) == [p1.record.task_id]


async def test_an_answer_never_crosses(hub, records, service) -> None:
    await join(service, WORK)
    mail = await hub.accept(WORK, "alice", ask("ops/bob"))
    answer = ask("alice", "the answer")
    with pytest.raises(UnknownAgent):
        await hub.accept(PERSONAL, "ops/bob", answer, task_id="tsk_a1")
    open_task = await records.get(WORK, mail.record.task_id)
    assert open_task is not None and open_task.state == TaskState.SUBMITTED
    done = await hub.accept(WORK, "ops/bob", answer, task_id="tsk_a1")
    assert done.record.task_id == mail.record.task_id
    assert done.record.state == TaskState.COMPLETED
    # The redelivery finds its own tenant's task only.
    again = await hub.accept(WORK, "ops/bob", answer, task_id="tsk_a1")
    assert again.record.task_id == mail.record.task_id
    with pytest.raises(UnknownAgent):
        await hub.accept(PERSONAL, "ops/bob", answer, task_id="tsk_a1")
    assert await records.answered(PERSONAL, "msg_a1") is None
    assert await records.answered(WORK, "msg_a1") == mail.record.task_id


async def test_the_expire_timer_carries_the_tasks_tenant(hub, docket, service) -> None:
    await join(service, WORK)
    record = await hub.send(WORK, "alice", ask("ops/bob"), wait=0)
    key = f"t:work:expire:{record.task_id}"
    assert [k for k, _ in docket.added] == [key]
    assert docket.added[0][1][0] == WORK


# The worker (TNT-15).


async def test_a_turn_is_queued_with_its_tasks_tenant(hub, docket, scripted) -> None:
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed()]
    record = await hub.send(WORK, "alice", ask(), wait=0.05)
    key = f"t:work:turn:{record.task_id}:1"
    assert docket.added == [(key, (WORK, record.task_id, 1))]
    assert turn_key(WORK, record.task_id, 1) == key
    assert record.runner_key == key
    scripted.gate.set()
    await asyncio.gather(*docket.tasks.values())


async def test_run_turn_runs_in_the_task_tenant_and_writes_there(
    hub, records, store, scripted
) -> None:
    scripted.results = [completed(cursor="r1")]
    made = await hub.accept(WORK, "alice", ask())
    done = await hub.run_turn(WORK, made.record.task_id, 1, runner="turn:x")
    assert done.state == TaskState.COMPLETED and done.tenant == WORK
    ours = await records.context(WORK, "alice", "assistant", made.record.context_id)
    assert ours is not None and ours.backend_cursor == "r1"
    keys = [k async for k in store.keys("")]
    assert keys and all(k.startswith("t:work:") for k in keys if ":" in k), keys
    assert not [k for k in keys if k.startswith(("t:personal:", "task:", "ctx:"))]


async def test_a_worker_with_the_wrong_tenant_finds_no_task(
    hub, records, scripted
) -> None:
    made = await hub.accept(WORK, "alice", ask())
    before = await records.get(WORK, made.record.task_id)
    with pytest.raises(TaskNotFound):
        await hub.run_turn(PERSONAL, made.record.task_id, 1, runner="turn:x")
    assert scripted.sent == []
    assert await records.get(WORK, made.record.task_id) == before
    assert await records.get(PERSONAL, made.record.task_id) is None


async def test_the_cancel_topic_and_runner_key_of_a_work_task(hub) -> None:
    from kubed.hotline.hub.records import cancel_topic

    assert cancel_topic(WORK, "tsk_1") == "t:work:cancel:task:tsk_1"


async def test_cancel_reaches_a_runner_in_its_own_tenant_only(
    hub, records, scripted
) -> None:
    scripted.gate = asyncio.Event()
    scripted.results = [completed(), completed()]
    runner = "mcp:tsk_same"
    for tenant in (WORK, PERSONAL):
        await hub.accept(tenant, "alice", ask(), task_id="tsk_same")
    runs = {
        tenant: asyncio.ensure_future(
            hub.run_turn(tenant, "tsk_same", 1, runner=runner)
        )
        for tenant in (WORK, PERSONAL)
    }

    async def working(tenant: str) -> bool:
        stored = await records.get(tenant, "tsk_same")
        return stored is not None and stored.state == TaskState.WORKING

    await until(lambda: working(WORK))
    await until(lambda: working(PERSONAL))
    await until(lambda: asyncio.sleep(0, len(scripted.sent) == 2))
    cancelled = await hub.cancel(WORK, "alice", "tsk_same")
    assert cancelled.state == TaskState.CANCELLED
    ended = await asyncio.wait_for(runs[WORK], ENDS)
    assert ended.state == TaskState.CANCELLED and ended.tenant == WORK
    assert not runs[PERSONAL].done()
    other = await records.get(PERSONAL, "tsk_same")
    assert other is not None and other.state == TaskState.WORKING
    assert other.runner_key == runner
    await hub.cancel(PERSONAL, "alice", "tsk_same")
    await asyncio.wait_for(runs[PERSONAL], ENDS)


async def test_stop_fails_each_tenants_running_turn(hub, records, scripted) -> None:
    scripted.gate = asyncio.Event()
    scripted.results = [completed(), completed()]
    runs = []
    for tenant in (WORK, PERSONAL):
        made = await hub.accept(tenant, "alice", ask(), task_id="tsk_same")
        runs.append(
            asyncio.ensure_future(
                hub.run_turn(tenant, made.record.task_id, 1, runner="turn:x")
            )
        )
    await until(lambda: asyncio.sleep(0, len(scripted.sent) == 2))
    await hub.stop()
    for tenant in (WORK, PERSONAL):
        stored = await records.get(tenant, "tsk_same")
        assert stored is not None and stored.state == TaskState.FAILED
        assert stored.status_message == SERVER_STOPPED
    scripted.gate.set()
    await asyncio.gather(*runs)


async def touch(records: TaskRecords, tenant: str, task_id: str) -> None:
    """Any write to a task, which ends a wait on it."""
    stored = await records.update(
        tenant,
        task_id,
        lambda old: old.model_copy(update={"status_message": "touched"}),
    )
    assert stored is not None


async def test_a_task_wait_hears_only_its_tenant(hub, records) -> None:
    for tenant in (WORK, PERSONAL):
        await hub.accept(tenant, "alice", ask(), task_id="tsk_same")
    version = (await hub.get(WORK, "alice", "tsk_same")).version
    waiting = asyncio.ensure_future(
        hub.wait(WORK, "alice", "tsk_same", after=version, timeout=ENDS)
    )
    await asyncio.sleep(0.05)
    await touch(records, PERSONAL, "tsk_same")
    await asyncio.sleep(0.1)
    assert not waiting.done()
    await touch(records, WORK, "tsk_same")
    woken = await asyncio.wait_for(waiting, ENDS)
    assert woken.tenant == WORK and woken.version > version


# Doors.


async def test_a_path_a_task_runs_in_the_carried_tenant(
    app, scripted, records, store
) -> None:
    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app.override(OpenAIResponsesBackend, scripted)
    scripted.results = [completed("hi", cursor="r1")]
    async with over_http(app, {"Hotline-Tenant": WORK}) as client:
        task = await call_tool_task(
            client, "send_message", {"to": "assistant", "message": "hi"}
        )
        out = (await asyncio.wait_for(task.result(), ENDS)).structured_content
        stored = await records.get(WORK, out["task_id"])
        assert stored is not None and stored.runner_key is None
        assert stored.tenant == WORK and out["message"] == "hi"
        ours = await records.context(
            WORK, f"default/{CALLER}", "assistant", stored.context_id
        )
        assert ours is not None and ours.backend_cursor == "r1"
        assert await records.get(PERSONAL, out["task_id"]) is None
        assert await records.get(DEFAULT_TENANT, out["task_id"]) is None
    # No name, so this read makes no inbox in personal either.
    unnamed = {"Hotline-Tenant": PERSONAL, "Hotline-Agent": None}
    async with over_http(app, unnamed) as client:
        with pytest.raises(Exception, match="not found"):
            await client.read_resource(f"a2a://tasks/{out['task_id']}")
    keys = [k async for k in store.keys("")]
    assert not [k for k in keys if k.startswith(("task:", "ctx:", "t:personal:"))]


async def test_tools_act_in_the_callers_tenant(
    app, hub, scripted, records, service
) -> None:
    """Path B on the real Docket: the worker runs the turn in the queued tenant."""
    await join(service, WORK, "wmember")
    scripted.results = [completed("hi back")]
    async with over_http(app, {"Hotline-Tenant": WORK}) as client:
        sent = await client.call_tool(
            "send_message", {"to": "assistant", "message": "hi", "wait_seconds": 5}
        )
        task_id = sent.structured_content["task_id"]
        names = await client.read_resource("a2a://agents/_index.md")
        read = await client.read_resource(f"a2a://tasks/{task_id}")
    assert "a2a://agents/ops/wmember" in names[0].text
    assert task_id in read[0].text
    assert sent.structured_content["message"] == "hi back"
    stored = await records.get(WORK, task_id)
    assert stored is not None and stored.state == TaskState.COMPLETED
    assert stored.runner_key is None
    async with over_http(app, {"Hotline-Tenant": PERSONAL}) as client:
        with pytest.raises(ToolError, match="not found"):
            await client.call_tool("cancel_task", {"task_id": task_id})
        with pytest.raises(Exception, match="not found"):
            await client.read_resource(f"a2a://tasks/{task_id}")
        names = await client.read_resource("a2a://agents/_index.md")
    assert "wmember" not in names[0].text
    async with over_http(app) as client:
        with pytest.raises(Exception, match="not found"):
            await client.read_resource(f"a2a://tasks/{task_id}")


async def test_a_bad_tenant_is_refused_on_every_mcp_call(app, hub) -> None:
    async with over_http(app, {"Hotline-Tenant": "Bad Tenant"}) as client:
        with pytest.raises(Exception, match="Hotline-Tenant must be a slug"):
            await client.list_tools()
        with pytest.raises(ToolError, match="Hotline-Tenant must be a slug"):
            await client.call_tool("send_message", {"to": "a", "message": "hi"})
        with pytest.raises(Exception, match="Hotline-Tenant must be a slug") as refused:
            await client.read_resource("a2a://tasks/tsk_1")
    assert "Bad Tenant" not in str(refused.value)


async def test_an_agent_tool_sends_in_the_callers_tenant(
    app, hub, docket, records
) -> None:
    headers = {
        "Hotline-Tenant": WORK,
        "Hotline-Tools": "agents",
        "Hotline-Agents": "assistant",
    }
    async with over_http(app, headers) as client:
        sent = await client.call_tool("assistant", {"message": "hi", "wait_seconds": 0})
    task_id = sent.structured_content["task_id"]
    stored = await records.get(WORK, task_id)
    assert stored is not None and stored.tenant == WORK
    assert await records.get(DEFAULT_TENANT, task_id) is None


# The races hold inside a tenant (MAIL-23).


async def test_racing_sends_in_a_tenant_all_stay_open_and_touch_no_other(
    hub, records, service, racy
) -> None:
    await join(service, WORK)
    await join(service, PERSONAL)
    other = await hub.accept(PERSONAL, "alice", ask("ops/bob"))
    sent = await asyncio.gather(
        *(hub.accept(WORK, "alice", ask("ops/bob", f"m{i}")) for i in range(4))
    )
    states = [(await records.get(WORK, a.record.task_id)).state for a in sent]  # type: ignore[union-attr]
    assert states == [TaskState.SUBMITTED] * 4
    assert sorted(await opened(records, WORK)) == sorted(a.record.task_id for a in sent)
    untouched = await records.get(PERSONAL, other.record.task_id)
    assert untouched is not None and untouched.state == TaskState.SUBMITTED
    assert await opened(records, PERSONAL) == [other.record.task_id]


async def test_racing_answers_in_a_tenant_complete_the_task_once(
    hub, records, service, racy
) -> None:
    await join(service, WORK)
    mail = await hub.accept(WORK, "alice", ask("ops/bob"))
    results = await asyncio.gather(
        *(
            hub.accept(WORK, "ops/bob", ask("alice", f"a{i}"), task_id=f"tsk_a{i}")
            for i in range(3)
        ),
        return_exceptions=True,
    )
    done = [r for r in results if not isinstance(r, BaseException)]
    assert len(done) == 1 and done[0].record.task_id == mail.record.task_id
    assert all(isinstance(r, UnknownAgent) for r in results if r not in done)
    stored = await records.get(WORK, mail.record.task_id)
    assert stored is not None and stored.state == TaskState.COMPLETED


async def test_an_expiry_racing_an_answer_in_a_tenant_ends_it_once(
    hub, records, service, mail, racy
) -> None:
    key = await join(service, WORK)
    sent = await hub.accept(WORK, "alice", ask("ops/bob"))
    task_id = sent.record.task_id
    other = await hub.accept(PERSONAL, "alice", ask("assistant"))
    await asyncio.gather(
        mail.expire(WORK, task_id, key),
        hub.accept(WORK, "ops/bob", ask("alice", "late"), task_id="tsk_late"),
        return_exceptions=True,
    )
    stored = await records.get(WORK, task_id)
    assert stored is not None
    assert stored.state in (TaskState.COMPLETED, TaskState.FAILED)
    untouched = await records.get(PERSONAL, other.record.task_id)
    assert untouched is not None and untouched.state == TaskState.SUBMITTED


# Configured agents and ``tenants`` (TNT-5, CFG-8).

SHARED = {"name": "assistant", "description": "Anywhere.", "backend": "main"}
WORKER = {"name": "wk", "description": "Only in work.", "backend": "main"}


@pytest.fixture
def tapp(engine):
    from kubed.hotline.main import create_app
    from tests.conftest import BACKENDS

    agents = [SHARED, {**WORKER, "tenants": [WORK]}]
    return create_app({**engine, "backends": BACKENDS, "agents": agents})


@pytest.fixture
async def thub(tapp, scripted, docket):
    from kubed.mcp.tasks import Docket

    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend
    from kubed.hotline.hub import Hub

    tapp.override(OpenAIResponsesBackend, scripted)
    tapp.override(Docket, docket)
    return await tapp.resolve(Hub)


def named(cards: Any) -> list[str]:
    return [c.name for c in cards]


async def test_a_configured_agent_is_in_every_tenant_unless_it_lists_some(
    tapp, thub
) -> None:
    from kubed.hotline.domain import EVERY, Selection
    from kubed.hotline.hub import Directory

    directory = await tapp.resolve(Directory)
    for tenant in (WORK, PERSONAL, "anything"):
        assert "assistant" in named(await directory.cards(tenant, status="all"))
    assert named(await directory.cards(WORK, status="all")) == ["assistant", "wk"]
    assert named(await directory.cards(PERSONAL, status="all")) == ["assistant"]
    assert (await directory.card(WORK, "wk")).name == "wk"
    assert (await directory.require(WORK, "wk")).name == "wk"
    selected = await directory.select(WORK, EVERY)
    assert [t.tool for t in selected] == ["assistant", "wk"]
    assert [t.tool for t in await directory.select(PERSONAL, EVERY)] == ["assistant"]
    for call in (directory.card(PERSONAL, "wk"), directory.require(PERSONAL, "wk")):
        with pytest.raises(UnknownAgent) as refused:
            await call
        assert "Available agents: assistant." in str(refused.value)
        assert WORK not in str(refused.value)
    scoped = Selection.parse("wk")
    assert await directory.select(PERSONAL, scoped) == []


async def test_a_send_to_an_agent_outside_the_tenant_is_unknown_over_every_door(
    tapp, thub, docket
) -> None:
    import httpx2

    from tests.a2a_client import rpc

    outside = {"Hotline-Tenant": PERSONAL}
    asgi = tapp.server.http_app()
    transport = httpx2.ASGITransport(app=asgi)
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as web:
        # A2A SendMessage and the card.
        sent = await rpc(
            web,
            "SendMessage",
            {
                "message": {
                    "messageId": "m",
                    "role": "ROLE_USER",
                    "parts": [{"text": "x"}],
                }
            },
            path="/agents/wk/a2a",
            headers=outside,
        )
        ghost = await rpc(
            web,
            "SendMessage",
            {
                "message": {
                    "messageId": "m",
                    "role": "ROLE_USER",
                    "parts": [{"text": "x"}],
                }
            },
            path="/agents/ghost/a2a",
            headers=outside,
        )
        assert sent.status_code == ghost.status_code == 404
        assert sent.json() == ghost.json()
        assert "wk" not in sent.text and WORK not in sent.text
        card = await web.get("/agents/wk/.well-known/agent-card.json", headers=outside)
        assert (card.status_code, card.json()["error"]) == (404, "not_found")
    # MCP send_message.
    async with over_http(tapp, outside) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("send_message", {"to": "wk", "message": "hi"})
    assert "Available agents: assistant." in str(refused.value)
    assert WORK not in str(refused.value)
    assert docket.added == []
    # ... and in work the same send is accepted.
    async with over_http(tapp, {"Hotline-Tenant": WORK}) as client:
        ok = await client.call_tool(
            "send_message", {"to": "wk", "message": "hi", "wait_seconds": 0}
        )
    assert ok.structured_content["task_id"]


async def test_the_same_agent_has_its_own_tasks_and_contexts_in_each_tenant(
    thub, records, scripted, docket
) -> None:
    scripted.results = [completed("w"), completed("p")]
    wire(docket, thub)
    w = await thub.send(WORK, "alice", ask(), wait=ENDS)
    p = await thub.send(PERSONAL, "alice", ask(), wait=ENDS)
    assert w.task_id != p.task_id and w.context_id != p.context_id
    assert (w.tenant, p.tenant) == (WORK, PERSONAL)
    for tenant, other, mine in ((WORK, PERSONAL, w), (PERSONAL, WORK, p)):
        page = await thub.list_tasks(tenant, "alice", TaskQuery(agent="assistant"))
        assert [t.task_id for t in page.tasks] == [mine.task_id]
        with pytest.raises(TaskNotFound):
            await thub.get(other, "alice", mine.task_id)


async def test_a_name_a_configured_agent_holds_can_be_joined_in_a_tenant_it_isnt_in(
    tapp, thub
) -> None:
    from kubed.hotline.domain import NameTaken
    from kubed.hotline.hub import Directory

    members = await tapp.resolve(Members)
    directory = await tapp.resolve(Directory)
    with pytest.raises(NameTaken):
        await members.register(WORK, Registration(namespace="default", name="wk"))
    joined = await members.register(
        PERSONAL, Registration(namespace="default", name="wk")
    )
    assert joined.member_key
    # Its name has no inbox in any tenant (MAIL-15), so no card lists the member.
    personal = await directory.cards(PERSONAL, status="all")
    assert [c.name for c in personal if c.name == "wk"] == []
    work = await directory.cards(WORK, status="all")
    assert [(c.name, c.kind) for c in work if c.name == "wk"] == [
        ("wk", "openai_responses")
    ]
    # MAIL-15 holds inside the tenant that has the agent: assistant is in both.
    for tenant in (WORK, PERSONAL):
        with pytest.raises(NameTaken):
            await members.register(
                tenant, Registration(namespace="default", name="assistant")
            )


async def test_the_default_agent_is_per_tenant(engine) -> None:
    from kubed.hotline.a2a.service import A2A
    from kubed.hotline.main import create_app
    from tests.conftest import BACKENDS

    only = {**WORKER, "tenants": [WORK]}
    app = create_app({**engine, "backends": BACKENDS, "agents": [only]})
    service = await app.resolve(A2A)
    assert await service.default_agent(WORK) == "default/wk"
    assert await service.default_agent(PERSONAL) is None
    named_ = create_app(
        {
            **engine,
            "backends": BACKENDS,
            "agents": [SHARED, only],
            "a2a": {"default_agent": "wk"},
        }
    )
    service = await named_.resolve(A2A)
    assert await service.default_agent(WORK) == "default/wk"
    assert await service.default_agent(PERSONAL) is None


async def test_the_default_agent_card_and_endpoint_are_404_outside_its_tenant() -> None:
    import httpx2

    from kubed.hotline.main import create_app
    from tests.a2a_client import rpc
    from tests.conftest import BACKENDS

    app = create_app(
        {
            "backends": BACKENDS,
            "agents": [SHARED, {**WORKER, "tenants": [WORK]}],
            "a2a": {"default_agent": "wk"},
        }
    )
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as web:
        gone = await web.get(
            "/.well-known/agent-card.json", headers={"Hotline-Tenant": PERSONAL}
        )
        assert (gone.status_code, gone.json()["detail"]) == (404, "No default agent.")
        ok = await web.get(
            "/.well-known/agent-card.json", headers={"Hotline-Tenant": WORK}
        )
        assert ok.status_code == 200
        answer = await rpc(
            web,
            "GetTask",
            {"id": "tsk_x"},
            path="/a2a",
            headers={"Hotline-Tenant": PERSONAL},
        )
        assert answer.status_code == 404


async def test_agent_tools_mode_lists_only_the_tenants_agents(tapp, thub) -> None:
    for tenant, tools in ((WORK, {"assistant", "wk"}), (PERSONAL, {"assistant"})):
        async with over_http(
            tapp, {"Hotline-Tenant": tenant, "Hotline-Tools": "agents"}
        ) as client:
            listed = {t.name for t in await client.list_tools()}
        assert tools <= listed
        assert ("wk" in listed) == (tenant == WORK)


async def test_http_agents_lists_the_tenants_agents(tapp, thub) -> None:
    import httpx2

    transport = httpx2.ASGITransport(app=tapp.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as web:
        for tenant, want in ((WORK, ["assistant", "wk"]), (PERSONAL, ["assistant"])):
            got = await web.get(
                "/agents", params={"status": "all"}, headers={"Hotline-Tenant": tenant}
            )
            assert got.status_code == 200
            body = got.json()
            rows = body["agents"] if isinstance(body, dict) else body
            assert [r["name"] for r in rows] == want


async def test_health_reports_each_configured_agent_once() -> None:
    import httpx2

    from kubed.hotline.main import create_app
    from tests.conftest import BACKENDS

    agents = [SHARED, {**WORKER, "tenants": [WORK, PERSONAL]}]
    app = create_app({"backends": BACKENDS, "agents": agents})
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as web:
        body = (await web.get("/health")).json()
    assert list(body["components"]["agents"]) == ["assistant", "wk"]
