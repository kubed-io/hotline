"""Two Hotline replicas on one Redis (STA use case 1, STA-13, STA-14): two real apps
in this process and loop, on one Redis and one ``store.prefix``, so they share the
store, the bus and Docket's queue. Each reads, hears and cancels the other's tasks,
delivers each turn once, and carries approvals and conversations across.

Nothing inside Hotline is faked: the only override is the backend's HTTP client,
both replicas reaching one ``OpenAIMock``, and the ``ran_on`` spy calls the real
``Hub.run_turn``. Every request is ``Hotline-Agent: alice``'s, and a task is read
through the door it was sent through: MCP's alice and A2A's are two callers (AUTH-3),
and either reading the other's task would find it not found. Redis only: two apps on the memory engine share their queue, store and
bus by prefix within one loop, so a replica pair is a Redis deployment.

Each replica serves in an asyncio task of its own, so a test can stop one (its own
``AsyncExitStack`` closes in the task that entered it, as anyio's scopes require) and
keep the other.

A replica that dies mid-turn (STA-11: its turn redelivered to the other and failed,
never sent twice) is covered by ``tests/test_hub_turns.py``, not here. No kubed-mcp
setting reaches Docket's redelivery timeout, and in one process a replica's teardown
always runs ``stop_hub`` first, which is ``test_a_stopped_replica_...``'s case.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx2
import pytest
from a2a.types import (
    CancelTaskRequest,
    GetTaskRequest,
    ListTasksRequest,
    StreamResponse,
    SubscribeToTaskRequest,
)
from a2a.types import TaskState as A2AState
from fastmcp import Client
from fastmcp_tasks import client_models as tasks_wire
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import QuickMCP
from kubed.mcp.protocol import types

from kubed.hotline.backends.live import LiveSource, LiveSources
from kubed.hotline.domain import DEFAULT_TENANT, TaskQuery, TaskState
from kubed.hotline.hub import Hub, LiveRecords, turn_key
from kubed.hotline.hub.records import cancel_topic, changed_topic
from kubed.hotline.main import create_app
from tests.a2a_sdk import a2a_client, a2a_send, status_of
from tests.fakes import until
from tests.mock_backends import OpenAIMock
from tests.served import BASE, ENDS, Served, config, posts, serving, stored
from tests.sockets import socket
from tests.streaming_asgi import StreamingASGITransport
from tests.test_listen import listened, mail
from tests.test_live_loader import agents, held

pytestmark = pytest.mark.unit

REDIS_HOST = os.environ.get("HOTLINE_TEST_REDIS_HOST")
# Alice's identities (AUTH-3, STA-1): no sign-in, and MCP's client is one kubed-mcp
# doesn't know (AUTH-4).
MCP_ALICE = "default/alice@.other"
A2A_ALICE = "default/alice@.a2a"
ALICE = {"Hotline-Agent": "alice"}
COMPLETED = A2AState.TASK_STATE_COMPLETED
STOPPED = "the server stopped; send again"
# B's wait in the hearing test: past ``ENDS / 2``, so a change the bus never sends
# fails the timing assertion, and short of ``ENDS``, so it does before the body's bound.
HEARD_WAIT = ENDS * 3 / 4


@pytest.fixture
def shared(own_prefix: str) -> dict[str, Any]:
    """The store and redis sections both replicas load: one Redis, and a prefix of
    the test's own."""
    if not REDIS_HOST:
        pytest.skip("HOTLINE_TEST_REDIS_HOST is not set")
    port = int(os.environ.get("HOTLINE_TEST_REDIS_PORT") or 6379)
    return {
        "store": {"engine": "redis", "prefix": own_prefix},
        "redis": {"host": REDIS_HOST, "port": port},
    }


@pytest.fixture
def ran_on(monkeypatch: pytest.MonkeyPatch) -> list[Hub]:
    """The hub of every ``Hub.run_turn`` call, in order, either replica's: path B's
    Docket work and path A's execution alike. Each goes on to the real method."""
    seen: list[Hub] = []
    real = Hub.run_turn

    async def run_turn(self: Hub, *args: Any, **options: Any) -> Any:
        seen.append(self)
        return await real(self, *args, **options)

    monkeypatch.setattr(Hub, "run_turn", run_turn)
    return seen


@dataclass
class Replica(Served):
    """A replica being served. ``http`` and ``mcp()`` send ``Hotline-Agent: alice``;
    ``stop()`` ends its lifespan as a rolling restart does, and the other replica
    serves on."""

    hub: Hub
    stop: Callable[[], Awaitable[None]]

    def mcp(self, headers: dict[str, str] | None = None, **options: Any) -> Client:
        return super().mcp({**ALICE, **(headers or {})}, **options)


async def _start(app: QuickMCP, mock: OpenAIMock) -> Replica:
    """Serves ``app`` in a task of its own until its ``stop()``; a startup that takes
    over ``ENDS`` fails with ``TimeoutError``.

    Its ``serving`` releases nothing: ``replicas`` releases the mock once, as the pair
    ends. A replica stopped mid-test leaves what the backend holds held, as a rolling
    restart does: released there, a gated turn would end on its own and race
    ``stop_hub``."""
    ready: asyncio.Future[Replica] = asyncio.get_running_loop().create_future()
    stopping = asyncio.Event()

    async def serve() -> None:
        try:
            async with AsyncExitStack() as stack:
                served = await stack.enter_async_context(
                    serving(app, mock, release=False)
                )
                http = await stack.enter_async_context(
                    httpx2.AsyncClient(
                        transport=StreamingASGITransport(served.asgi),
                        base_url=BASE,
                        headers=ALICE,
                    )
                )
                hub = await app.resolve(Hub)
                ready.set_result(
                    Replica(app=app, asgi=served.asgi, http=http, hub=hub, stop=stop)
                )
                await stopping.wait()
        except BaseException as error:
            if not ready.done():
                ready.set_exception(error)
            raise

    async def stop() -> None:
        stopping.set()
        # Shielded: the replica's own exit is bounded by ``serving``.
        await asyncio.shield(task)

    task = asyncio.create_task(serve())
    try:
        async with asyncio.timeout(ENDS):
            return await ready
    except BaseException:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise


@asynccontextmanager
async def replicas(
    shared: dict[str, Any], mock: OpenAIMock, sources: LiveSources | None = None
) -> AsyncIterator[tuple[Replica, Replica]]:
    """Two replicas on ``shared``, both reaching ``mock``, and both declaring
    ``sources`` when given. Leaving releases ``mock``, then stops both. A stop's
    failure is raised only when the body succeeded; else it is a note on the body's."""
    started: list[Replica] = []
    try:
        for _ in range(2):
            app = create_app(config(shared))
            if sources is not None:
                app.override(LiveSources, sources)
            started.append(await _start(app, mock))
        yield started[0], started[1]
    except BaseException as failure:
        for error in await _stop_all(mock, started):
            failure.add_note(f"A replica's stop failed too: {error!r}")
        raise
    stopped = await _stop_all(mock, started)
    if stopped:
        raise stopped[0]


async def _stop_all(mock: OpenAIMock, started: list[Replica]) -> list[BaseException]:
    """Releases ``mock``, then stops every replica: the errors the stops raised."""
    mock.release()
    ended = await asyncio.gather(*(r.stop() for r in started), return_exceptions=True)
    return [error for error in ended if isinstance(error, BaseException)]


@asynccontextmanager
async def background() -> AsyncIterator[Callable[[Awaitable[Any]], asyncio.Task[Any]]]:
    """A ``start`` that runs a coroutine as a task of the test. Leaving cancels every
    task still running and reads each outcome, so none outlives the clients it uses
    or reports an exception nobody retrieved over the test's own failure."""
    tasks: list[asyncio.Task[Any]] = []

    def start(work: Awaitable[Any]) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(work)
        tasks.append(task)
        return task

    try:
        yield start
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def split(pair: tuple[Replica, Replica], hub: Hub) -> tuple[Replica, Replica]:
    """The replica whose hub is ``hub``, then the other."""
    [mine] = [r for r in pair if r.hub is hub]
    [other] = [r for r in pair if r.hub is not hub]
    return mine, other


@pytest.fixture
async def listeners(
    shared: dict[str, Any],
) -> AsyncIterator[Callable[[str], Awaitable[int]]]:
    """How many listen on a bus topic, as Redis counts its channel's subscribers
    (``<prefix>:bus:<topic>``, Task 1's finding 3). Reading it subscribes nothing."""
    import redis.asyncio

    prefix = shared["store"]["prefix"]
    client = redis.asyncio.Redis(**shared["redis"])

    async def count(topic: str) -> int:
        [(_, subscribers)] = await client.pubsub_numsub(f"{prefix}:bus:{topic}")
        return subscribers

    try:
        yield count
    finally:
        await client.aclose()


def polled(mock: OpenAIMock) -> bool:
    """The background response has been polled once at least."""
    return any(r.method == "GET" for r in mock.requests)


async def test_a_task_started_on_a_is_read_on_b(shared) -> None:
    mock = OpenAIMock()
    async with (
        replicas(shared, mock) as (a, b),
        a.mcp(mode="legacy") as on_a,
        b.mcp(mode="legacy") as on_b,
    ):
        async with asyncio.timeout(ENDS):
            sent = await on_a.call_tool(
                "send_message", {"to": "assistant", "message": "hi"}
            )
            out = sent.structured_content
            read = await on_b.read_resource(f"a2a://tasks/{out['task_id']}")
            # ``polling`` sends ``returnImmediately``: the send answers at once.
            _, a2a_a = await a2a_client(a.http, "assistant", polling=True)
            _, a2a_b = await a2a_client(b.http, "assistant")
            task = await a2a_send(a2a_a, "hello")

            async def completed() -> bool:
                got = await a2a_b.get_task(GetTaskRequest(id=task.id))
                return got.status.state == COMPLETED

            await until(completed, timeout=ENDS)
            listed = await a2a_b.list_tasks(ListTasksRequest())
            record = await stored(b.app, task.id, A2A_ALICE)
        seen = posts(mock)
    assert (out["state"], out["message"]) == ("completed", "turn 1")
    assert json.loads(read[0].text) == out
    # A2A's alice lists her own task, never MCP's alice's (AUTH-3).
    assert {t.id for t in listed.tasks} == {task.id}
    assert (record.state, record.caller) == (TaskState.COMPLETED, A2A_ALICE)
    assert sorted(p.json["input"] for p in seen) == ["hello", "hi"]


async def test_b_hears_when_a_finishes(shared, listeners) -> None:
    """Each door's waiter on B hears its task finish on A. A task is read only
    through the door that sent it (AUTH-3), so each door sends its own."""
    mock = OpenAIMock()
    events: list[StreamResponse] = []
    async with (
        replicas(shared, mock) as (a, b),
        a.mcp(mode="legacy") as on_a,
        b.mcp(mode="legacy") as on_b,
    ):
        async with asyncio.timeout(ENDS):
            sent = await on_a.call_tool(
                "send_message",
                {"to": "assistant", "message": "gated", "wait_seconds": 0},
            )
            task_id = sent.structured_content["task_id"]
            _, polling = await a2a_client(a.http, "assistant", polling=True)
            streamed_id = (await a2a_send(polling, "gated")).id
            # Both turns are sent and held: no write comes before their results.
            await until(lambda: mock.waiting == 2, timeout=ENDS)
            _, streaming = await a2a_client(b.http, "assistant", streaming=True)

            async def subscribe() -> None:
                request = SubscribeToTaskRequest(id=streamed_id)
                async for event in streaming.subscribe(request):
                    events.append(event)

            async with background() as start:
                # A fraction of a second is written in ms (RES-17).
                wait = f"{int(HEARD_WAIT * 1000)}ms"
                waiting = start(
                    on_b.read_resource(f"a2a://tasks/{task_id}?wait={wait}")
                )
                subscribed = start(subscribe())

                async def both_wait() -> bool:
                    heard = [
                        await listeners(changed_topic(DEFAULT_TENANT, t))
                        for t in (task_id, streamed_id)
                    ]
                    return heard == [1, 1]

                # Both wait on B: B's task read and B's subscription each listen.
                await until(both_wait, timeout=ENDS)
                loop = asyncio.get_running_loop()
                mock.gate.set()
                opened = loop.time()
                got = await waiting
                took = loop.time() - opened
                # The plan's one timing assertion. Without the bus, B's read
                # would return only once its own wait ran out, at ``HEARD_WAIT``:
                # asserted here, before the subscription that would never end.
                assert took < ENDS / 2, took
                await subscribed
        seen = posts(mock)
    read = json.loads(got[0].text)
    assert (read["state"], read["message"]) == ("completed", "turn 1")
    assert events[0].WhichOneof("payload") == "task"
    assert status_of(events[-1]).state == COMPLETED
    assert len(seen) == 2


async def test_a_path_b_turn_is_cancelled_from_the_other_replica(
    shared, ran_on
) -> None:
    """A running path B turn hears a cancel sent to the other replica through
    ``docket.cancel(runner_key)``: its request is cut while the backend still holds
    it, and its runner's cleanup clears its key."""
    mock = OpenAIMock()
    async with replicas(shared, mock) as pair:
        async with asyncio.timeout(ENDS):
            _, on_a = await a2a_client(pair[0].http, "assistant", polling=True)
            task = await a2a_send(on_a, "gated")
            await until(lambda: ran_on and mock.waiting == 1, timeout=ENDS)
            _, other = split(pair, ran_on[0])
            running = await stored(other.app, task.id, A2A_ALICE)
            _, there = await a2a_client(other.http, "assistant")
            cancelled = await there.cancel_task(CancelTaskRequest(id=task.id))

            async def released() -> bool:
                return (await stored(other.app, task.id, A2A_ALICE)).runner_key is None

            # Cut, not answered: the gate never opens before both hold.
            await until(lambda: mock.waiting == 0, timeout=ENDS)
            await until(released, timeout=ENDS)
            record = await stored(other.app, task.id, A2A_ALICE)
        seen = posts(mock)
    assert running.runner_key == turn_key(DEFAULT_TENANT, task.id, 1)
    assert A2AState.Name(cancelled.status.state) == "TASK_STATE_CANCELED"
    assert (record.state, record.status_message) == (
        TaskState.CANCELLED,
        "cancelled by the caller",
    )
    assert len(seen) == 1
    assert len(ran_on) == 1


async def test_a_path_a_turn_is_cancelled_from_the_other_replica(
    shared, ran_on, listeners
) -> None:
    """A running path A turn hears a cancel sent to the other replica over the bus
    topic ``t:<tenant>:cancel:task:<id>``, on which its execution listens. The cancel
    is MCP's ``cancel_task``: only MCP's alice may cancel her task (AUTH-3)."""
    mock = OpenAIMock()
    async with replicas(shared, mock) as pair, pair[0].mcp() as on_a:
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                on_a, "send_message", {"to": "assistant", "message": "gated"}
            )
            await until(lambda: ran_on and mock.waiting == 1, timeout=ENDS)
            _, other = split(pair, ran_on[0])
            page = await other.hub.list_tasks(
                DEFAULT_TENANT, MCP_ALICE, TaskQuery(agent="assistant")
            )
            [running] = page.tasks
            heard = await listeners(cancel_topic(DEFAULT_TENANT, running.task_id))
            async with other.mcp(mode="legacy") as there:
                cancelled = await there.call_tool(
                    "cancel_task", {"task_id": running.task_id}
                )
            # It ends only if its runner heard: the gate never opens before then.
            out = (await task.result()).structured_content
            await until(lambda: mock.waiting == 0, timeout=ENDS)
            record = await stored(other.app, running.task_id, MCP_ALICE)
        seen = posts(mock)
    assert running.runner_key == f"mcp:{running.task_id}"
    assert heard == 1
    assert cancelled.structured_content["state"] == "cancelled"
    assert (out["task_id"], out["state"]) == (running.task_id, "cancelled")
    assert (record.state, record.status_message, record.runner_key) == (
        TaskState.CANCELLED,
        "cancelled by the caller",
        None,
    )
    assert len(seen) == 1
    assert len(ran_on) == 1


async def test_each_turn_reaches_the_agent_once(
    shared, ran_on, record_testsuite_property
) -> None:
    mock = OpenAIMock()
    messages = [f"message {n}" for n in range(10)]
    async with (
        replicas(shared, mock) as (a, b),
        a.mcp(mode="legacy") as on_a,
        b.mcp(mode="legacy") as on_b,
    ):
        async with asyncio.timeout(ENDS):
            sent = await asyncio.gather(
                *(
                    (on_a if n % 2 else on_b).call_tool(
                        "send_message", {"to": "assistant", "message": text}
                    )
                    for n, text in enumerate(messages)
                )
            )
        seen = posts(mock)
    outs = [s.structured_content for s in sent]
    # Which worker took each turn is Docket's: one taking all 10 is not a failure,
    # and is recorded.
    turns = {"a": sum(h is a.hub for h in ran_on), "b": sum(h is b.hub for h in ran_on)}
    record_testsuite_property("turns_run_per_replica", turns)
    assert [(o["state"], o["message"]) for o in outs] == [("completed", "turn 1")] * 10
    assert len({o["task_id"] for o in outs}) == 10
    assert len(seen) == 10
    assert sorted(p.json["input"] for p in seen) == sorted(messages)
    assert turns["a"] + turns["b"] == len(ran_on) == 10


async def test_a_stopped_replica_fails_its_turn_and_the_other_reads_it(
    shared, ran_on
) -> None:
    """Review Focus 1: a rolling restart stops the replica running a turn. Its
    ``stop_hub`` fails the task, and the other replica reads that while the stop is
    still draining: Docket's worker waits for the running turn, which the backend
    holds, rather than cancel it. Once the backend answers, the stop ends, and the
    late answer is never applied."""
    mock = OpenAIMock()
    async with replicas(shared, mock) as pair:
        async with asyncio.timeout(ENDS):
            async with pair[0].mcp(mode="legacy") as on_a:
                sent = await on_a.call_tool(
                    "send_message",
                    {"to": "assistant", "message": "gated", "wait_seconds": 0},
                )
            task_id = sent.structured_content["task_id"]
            await until(lambda: ran_on and mock.waiting == 1, timeout=ENDS)
            runs, other = split(pair, ran_on[0])
            async with other.mcp(mode="legacy") as there:

                async def read() -> dict[str, Any]:
                    got = await there.read_resource(f"a2a://tasks/{task_id}")
                    return json.loads(got[0].text)

                failed: list[dict[str, Any]] = []

                async def reads_failed() -> bool:
                    failed[:] = [await read()]
                    return failed[0]["state"] == "failed"

                async with background() as start:
                    stopping = start(runs.stop())
                    await until(reads_failed, timeout=ENDS)
                    draining, held = not stopping.done(), mock.waiting
                    mock.gate.set()
                    await stopping
                after = await read()
            seen = posts(mock)
    assert failed[0]["status_message"] == STOPPED
    assert (draining, held) == (True, 1), "the drain waits for the held turn"
    assert (after["state"], after["status_message"]) == ("failed", STOPPED)
    assert len(seen) == 1
    assert len(ran_on) == 1


async def test_a_job_started_on_a_stopped_replica_is_finished_by_the_other(
    shared, ran_on, fast_checks
) -> None:
    """STA-14, STA-19: the replica that sent a background turn stops while its job
    runs. Its stop leaves the pending task alone, and the other replica's checks,
    from the timers on the shared Docket, bring the result: nothing is sent again."""
    mock = OpenAIMock()
    async with replicas(shared, mock) as pair:
        async with asyncio.timeout(ENDS):
            async with pair[0].mcp(mode="legacy") as on_a:
                sent = await on_a.call_tool(
                    "send_message",
                    {"to": "worker", "message": "work", "wait_seconds": 0},
                )
            task_id = sent.structured_content["task_id"]

            async def pending() -> bool:
                return (await stored(pair[0].app, task_id, MCP_ALICE)).job is not None

            await until(lambda: ran_on, timeout=ENDS)
            await until(pending, timeout=ENDS)
            runs, other = split(pair, ran_on[0])
            await runs.stop()
            left = await stored(other.app, task_id, MCP_ALICE)
            checked = sum(r.method == "GET" for r in mock.requests)
            mock.finish("resp_1")

            async def completed() -> bool:
                record = await stored(other.app, task_id, MCP_ALICE)
                return record.state == TaskState.COMPLETED

            await until(completed, timeout=ENDS)
            async with other.mcp(mode="legacy") as there:
                got = await there.read_resource(f"a2a://tasks/{task_id}")
        seen = list(mock.requests)
    read = json.loads(got[0].text)
    assert (left.state, left.job, left.runner_key) == (
        TaskState.WORKING,
        "resp_1",
        None,
    )
    assert (read["state"], read["message"]) == ("completed", "done")
    assert [r.path for r in seen if r.method == "POST"] == ["/v1/responses"]
    assert sum(r.method == "GET" for r in seen) > checked, "the other one checked"
    assert len(ran_on) == 1


async def test_an_approval_asked_on_a_is_answered_on_b(shared, ran_on) -> None:
    """Review Focus 2: the answer turn runs once, from whichever worker takes it."""
    mock = OpenAIMock()
    async with (
        replicas(shared, mock) as (a, b),
        a.mcp(mode="legacy") as on_a,
        b.mcp(mode="legacy") as on_b,
    ):
        async with asyncio.timeout(ENDS):
            sent = await on_a.call_tool(
                "send_message", {"to": "deployer", "message": "deploy"}
            )
            asked = sent.structured_content
            [pending] = asked["pending_inputs"]
            answer: dict[str, Any] = {
                "to": "deployer",
                "task_id": asked["task_id"],
                "inputs": {pending["input_id"]: True},
            }
            done = (await on_b.call_tool("send_message", answer)).structured_content
            record = await stored(a.app, asked["task_id"], MCP_ALICE)
        seen = posts(mock)
    assert asked["state"] == "input_required"
    assert (done["task_id"], done["state"], done["message"]) == (
        asked["task_id"],
        "completed",
        "deployed",
    )
    assert record.state == TaskState.COMPLETED
    assert len(ran_on) == 2
    first, second = seen
    assert first.json["input"] == "deploy"
    [answered] = [
        i for i in second.json["input"] if i["type"] == "mcp_approval_response"
    ]
    assert answered["approve"] is True
    assert answered["approval_request_id"] == pending["input_id"]


async def test_a_task_parked_on_a_hears_tasks_cancel_on_b(shared) -> None:
    """MCP-17, STA-13: B's ``tasks/cancel`` reads the park index A wrote. While the
    task waits on its input it is only dismissed; answered since, it is cancelled."""
    mock = OpenAIMock()
    async with (
        replicas(shared, mock) as (a, b),
        a.mcp() as on_a,
        b.mcp() as tasks_on_b,
        b.mcp(mode="legacy") as on_b,
    ):
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                on_a, "send_message", {"to": "deployer", "message": "deploy"}
            )
            await task.wait(state="input_required", timeout=ENDS)
            page = await a.hub.list_tasks(
                DEFAULT_TENANT, MCP_ALICE, TaskQuery(agent="deployer")
            )
            [parked] = page.tasks
            cancel = tasks_wire.CancelTaskRequest(
                params=tasks_wire.CancelTaskRequestParams(task_id=task.task_id)
            )
            await tasks_on_b.session.send_request(cancel, types.Result)
            kept = await stored(b.app, parked.task_id, MCP_ALICE)
            [pending] = kept.pending_inputs
            answer: dict[str, Any] = {
                "to": "deployer",
                "task_id": parked.task_id,
                "inputs": {pending.input_id: True},
                "message": "gated",
                "wait_seconds": 0,
            }
            await on_b.call_tool("send_message", answer)
            await until(lambda: mock.waiting == 1, timeout=ENDS)
            await tasks_on_b.session.send_request(cancel, types.Result)
            record = await stored(a.app, parked.task_id, MCP_ALICE)
        seen = posts(mock)
    assert kept.state == TaskState.INPUT_REQUIRED
    assert (record.state, record.status_message) == (
        TaskState.CANCELLED,
        "cancelled by the caller",
    )
    assert len(seen) == 2


async def test_a_conversation_continues_across_replicas(shared) -> None:
    """Review Focus 3: the follow-up on B carries A's response id, so the agent keeps
    its thread."""
    mock = OpenAIMock()
    async with (
        replicas(shared, mock) as (a, b),
        a.mcp(mode="legacy") as on_a,
        b.mcp(mode="legacy") as on_b,
    ):
        async with asyncio.timeout(ENDS):
            sent = await on_a.call_tool(
                "send_message", {"to": "assistant", "message": "hi"}
            )
            first = sent.structured_content
            again = {
                "to": "assistant",
                "message": "again",
                "context_id": first["context_id"],
            }
            second = (await on_b.call_tool("send_message", again)).structured_content
        seen = posts(mock)
    assert (first["state"], first["message"]) == ("completed", "turn 1")
    assert (second["state"], second["message"]) == ("completed", "turn 2")
    assert second["context_id"] == first["context_id"]
    asked_first, asked_again = seen
    assert "previous_response_id" not in asked_first.json
    # The mock names its first response ``resp_1``.
    assert asked_again.json["previous_response_id"] == "resp_1"


async def test_one_subscriber_per_running_path_a_turn(
    shared, record_testsuite_property
) -> None:
    """The epic's open question: what a running MCP-task turn holds on Redis. Each
    holds one pubsub connection from the subscriber pool (one SUBSCRIBE) on its task's
    cancel topic, and lets go when it ends. ``NUMSUB`` is exact, so it is asserted.
    The rest of the client delta is pools (the store's, the subscriber's, Docket's)
    growing under concurrent turns and keeping their connections, so it is recorded,
    not asserted."""
    import redis.asyncio

    turns = 5
    mock = OpenAIMock()
    prefix = shared["store"]["prefix"]
    redis_client = redis.asyncio.Redis(**shared["redis"])

    async def clients() -> int:
        return int((await redis_client.info("clients"))["connected_clients"])

    async def numsub(task_ids: list[str]) -> list[int]:
        channels = [f"{prefix}:bus:{cancel_topic(DEFAULT_TENANT, t)}" for t in task_ids]
        return [n for _, n in await redis_client.pubsub_numsub(*channels)]

    try:
        async with (
            serving(create_app(config(shared)), mock) as served,
            served.mcp(ALICE) as client,
        ):
            async with asyncio.timeout(ENDS):
                warm = await call_tool_task(
                    client, "send_message", {"to": "assistant", "message": "warm"}
                )
                await warm.result()
                before = await clients()
                [warmed] = (
                    await (await served.app.resolve(Hub)).list_tasks(
                        DEFAULT_TENANT, MCP_ALICE, TaskQuery(agent="assistant")
                    )
                ).tasks
                started = await asyncio.gather(
                    *(
                        call_tool_task(
                            client,
                            "send_message",
                            {"to": "assistant", "message": "gated"},
                        )
                        for _ in range(turns)
                    )
                )
                await until(lambda: mock.waiting == turns, timeout=ENDS)
                page = await (await served.app.resolve(Hub)).list_tasks(
                    DEFAULT_TENANT, MCP_ALICE, TaskQuery(agent="assistant")
                )
                ids = [t.task_id for t in page.tasks if t.task_id != warmed.task_id]
                during_subscribers = await numsub(ids)
                during = await clients()
                mock.gate.set()
                results = [(await t.result()).structured_content for t in started]

                async def released() -> bool:
                    return await numsub(ids) == [0] * turns

                await until(released, timeout=ENDS)
                after = await clients()
    finally:
        await redis_client.aclose()
    record_testsuite_property("redis_clients_per_turn", (during - before) / turns)
    record_testsuite_property("redis_clients_before", before)
    record_testsuite_property("redis_clients_during", during)
    record_testsuite_property("redis_clients_after", after)
    assert len(ids) == turns
    assert during_subscribers == [1] * turns
    assert [r["state"] for r in results] == ["completed"] * turns


async def test_a_listen_grant_is_taken_once_across_replicas(shared) -> None:
    """MCP-43: a grant read on A opens on B, whose socket hears a send through A;
    the same grant on A is then used."""
    mock = OpenAIMock()
    async with (
        replicas(shared, mock) as (a, b),
        a.mcp({"Hotline-Agent": "docs"}, mode="legacy") as docs,
        a.mcp(mode="legacy") as alice,
    ):
        async with asyncio.timeout(ENDS):
            path = await listened(docs)
            async with socket(b.asgi, path) as ws:
                await ws.accepted()
                await ws.silent(0.2)
                await mail(alice)
                frame = await ws.text()
            async with socket(a.asgi, path) as again:
                await again.accepted()
                closed = await again.closed()
    assert frame == "Mail from alice: read a2a://inbox/next until its message is null"
    assert closed == (4001, "expired or used: read a2a://inbox/_listen again")


CAT = LiveSources((LiveSource("cat", "cat", None, ()),))


async def test_a_live_set_written_on_one_replica_is_seen_on_the_other(shared) -> None:
    """STA-20: A's replace is a message B's loader hears."""
    async with replicas(shared, OpenAIMock(), CAT) as (a, b):
        await (await a.app.resolve(LiveRecords)).replace("cat", agents("x"))
        await until(lambda: held(b.app), timeout=ENDS)
        assert await held(b.app) == ["x"]
