"""Fakes shared by the hub's tests."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from kubed.mcp import LoadedConfig, load_config

from kubed.hotline.backends import (
    Backend,
    BackendTask,
    JobEvent,
    Progress,
    TurnResult,
)
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    PendingInput,
    SendRequest,
    TaskRecord,
    TaskState,
    agent_message,
)
from kubed.hotline.hub import Hub
from kubed.hotline.main import components

# The name a test's MCP client sends unless it names its own: a send needs one
# (MCP-41).
CALLER = "tester"
# Its identity (AUTH-3, STA-1): no sign-in, and a client kubed-mcp doesn't know
# (fastmcp's ``clientInfo``), so ``other`` (AUTH-4).
CALLER_ID = "default/tester@.other"


def naming(
    headers: Mapping[str, str | None] | None = None, url: str = ""
) -> dict[str, str]:
    """``headers`` with ``Hotline-Agent: tester`` unless they, or ``url``'s
    ``?agent=``, name a caller; a header given as None isn't sent, so
    ``{"Hotline-Agent": None}`` is a client with no name."""
    merged = dict(headers or {})
    if "agent" not in parse_qs(urlsplit(url).query):
        merged.setdefault("Hotline-Agent", CALLER)
    return {name: value for name, value in merged.items() if value is not None}


def load_file(tmp_path: Path, text: str, **environ: str) -> LoadedConfig:
    """The config ``text`` loads as ``config.yaml`` under ``tmp_path``, with
    ``environ`` the whole environment: a reference is read only from a file (CFG-21),
    which a config given in code can't hold. An app is ``build(load_file(...))``."""
    path = tmp_path / "config.yaml"
    path.write_text(text)
    return load_config(
        components=components(), environ={"CONFIG_FILE": str(path), **environ}
    )


def failing_once(real: Any, failure: Exception) -> Any:
    """``real``, raising ``failure`` on its first call only."""
    calls: list[int] = []

    async def once(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise failure
        return await real(*args, **kwargs)

    return once


async def seconds_left(app: Any, key: str) -> int:
    """The remaining seconds of the store key ``key``: -1 for none, -2 missing."""
    from kubed.mcp.store import Store

    store = await app.resolve(Store)
    conn = await store._conn()
    return await conn.ttl(store._full(key))


async def new_task(
    hub: Hub, text: str = "hello", caller: str = "alice", to: str = "assistant"
) -> TaskRecord:
    """A submitted task, as ``accept`` leaves it."""
    accepted = await hub.accept(
        DEFAULT_TENANT, caller, SendRequest(to=to, message=text)
    )
    return accepted.record


def completed(text: str = "hi", **fields: Any) -> TurnResult:
    """A turn that completed with the agent's ``text``."""
    return TurnResult(state=TaskState.COMPLETED, message=agent_message(text), **fields)


def pending(*ids: str) -> list[PendingInput]:
    """An approval pending under each of ``ids``."""
    return [PendingInput(input_id=i, kind="approval", prompt="May I?") for i in ids]


async def until(condition: Callable[[], Any], *, timeout: float = 2.0) -> None:
    """Yields until ``condition()`` holds; it may be a coroutine function."""
    async with asyncio.timeout(timeout):
        while True:
            held = condition()
            if inspect.isawaitable(held):
                held = await held
            if held:
                return
            await asyncio.sleep(0.001)


async def closed(self: Any, *args: Any, **kwargs: Any) -> None:
    """``Bus.wait_for`` on a closed bus: None at once (kubed-mcp 0.10). Installed with
    ``monkeypatch.setattr(Bus, "wait_for", closed)``. It yields to the loop once,
    which a closed bus needn't: on the memory engine a loop that spins on it would
    otherwise never let a test's ``asyncio.timeout`` fire."""
    await asyncio.sleep(0)


def lost_cancel(records: Any, monkeypatch: Any) -> asyncio.Event:
    """``records.wait`` whose first call loses its cancel, as 3.11's ``wait_for``
    under redis-py can: it waits until cancelled, then drops the ``CancelledError``
    without ``uncancel()`` and returns the task as stored, a finished read. Every
    later call is the real wait. The event is set once the first call waits."""
    real = records.wait
    waiting = asyncio.Event()
    calls: list[int] = []

    async def wait(tenant: str, task_id: str, *, after: int, timeout: float) -> Any:
        calls.append(1)
        if len(calls) > 1:
            return await real(tenant, task_id, after=after, timeout=timeout)
        waiting.set()
        # Lost: ``cancelling()`` stays raised.
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.Event().wait()
        return await records.get(tenant, task_id)

    monkeypatch.setattr(records, "wait", wait)
    return waiting


class FakeDocket:
    """Stands for ``Docket``: records what is added and cancelled.

    ``add(fn, key=...)`` returns a callable that records ``(key, args)``. Given
    ``run``, it also schedules ``run(*args, key)`` as an asyncio task kept by key,
    which ``cancel(key)`` cancels.

    ``add(fn, when=dt, key=...)`` is a timer, kept only when the key has none (as
    Docket does): the call records ``(key, args)`` and
    ``when`` (``whens[key]``) and keeps ``(fn, args)`` in ``timers[key]``, running
    nothing. ``fire(key)`` awaits it once and forgets it; ``cancel(key)`` forgets it.
    """

    def __init__(self, run: Callable[..., Awaitable[Any]] | None = None) -> None:
        self.added: list[tuple[str, tuple]] = []
        self.replaced: list[tuple[str, tuple]] = []
        self.cancelled: list[str] = []
        self.tasks: dict[str, asyncio.Task] = {}
        self.timers: dict[str, tuple[Callable[..., Any], tuple]] = {}
        self.whens: dict[str, datetime] = {}
        # What a timer's function takes by name besides its args, as a worker injects
        # it (``Inject[Mail]``): ``wire`` fills it.
        self.provided: dict[str, Any] = {}
        self._run = run

    def add(
        self,
        function: Callable[..., Any],
        when: datetime | None = None,
        *,
        key: str,
    ) -> Callable[..., Any]:
        async def call(*args: Any) -> None:
            self.added.append((key, args))
            if when is not None:
                # pydocket 0.33.2: a key that is scheduled already keeps its first
                # timer (``ALREADY_SCHEDULED``); only ``replace`` puts another.
                if key not in self.timers:
                    self.whens[key] = when
                    self.timers[key] = (function, args)
            elif self._run is not None and key not in self.tasks:
                self.tasks[key] = asyncio.ensure_future(self._run(*args, key))

        return call

    async def fire(self, key: str) -> None:
        """Run the timer scheduled under ``key`` once, awaited, and forget it."""
        if key not in self.timers:
            raise KeyError(
                f"no timer under {key!r}: scheduled are {sorted(self.timers)}"
            )
        function, args = self.timers.pop(key)
        self.whens.pop(key, None)
        named = inspect.signature(function).parameters
        result = function(
            *args, **{k: v for k, v in self.provided.items() if k in named}
        )
        if inspect.isawaitable(result):
            await result

    def replace(
        self, function: Callable[..., Any], when: datetime, key: str
    ) -> Callable[..., Any]:
        """``Docket.replace``: the timer under ``key`` becomes this one. Recorded in
        ``replaced`` as ``(key, args)``, with the new ``when`` in ``whens``."""

        async def call(*args: Any) -> None:
            self.replaced.append((key, args))
            self.whens[key] = when
            self.timers[key] = (function, args)

        return call

    async def cancel(self, key: str) -> None:
        self.cancelled.append(key)
        self.timers.pop(key, None)
        self.whens.pop(key, None)
        task = self.tasks.get(key)
        if task is not None:
            task.cancel()


def docketed(app: Any) -> FakeDocket:
    """Gives ``app`` a ``FakeDocket``, so a test seeds a task through ``Hub.accept``
    outside serving: a task that joins a queue arms its fallback on Docket before it
    is created (STA-18)."""
    from kubed.mcp.tasks import Docket

    docket = FakeDocket()
    app.override(Docket, docket)
    return docket


def wire(docket: FakeDocket, hub: Hub, mail: Any = None) -> None:
    """``docket`` runs each queued turn on ``hub``, as a worker does, and a fired timer
    gets the ``hub`` and the ``mail`` its function takes by those names."""
    docket.provided.update(hub=hub, **({} if mail is None else {"mail": mail}))

    async def turn(tenant: str, task_id: str, number: int, key: str) -> None:
        await hub.run_turn(tenant, task_id, number, runner=key)

    docket._run = turn


class Scripted(Backend):
    """A backend that plays ``results`` in order, one per ``send`` or ``answer``.

    Each call is recorded first: ``sent`` holds the texts, ``answered`` the
    ``(input_id, value, reason)`` of each input an answer answers, ``cancelled`` the
    task ids, ``handed`` the ``backend_state`` each ``send`` was handed, and
    ``cancel_handed`` the one each ``cancel`` was. Then the call
    waits on ``gate`` when given, and raises ``raises`` when given. Installed with ``app.override(OpenAIResponsesBackend, scripted)``.

    ``check`` plays ``checks`` in order, one per call, raising an item that is an
    exception; ``checked`` holds the ``backend_state`` each was handed, and
    ``payloads`` the ``payload``. It waits on ``gate`` too, and never raises
    ``raises``.

    ``event`` plays ``events`` in order, one per call: what the body said.
    """

    kind = "scripted"

    def __init__(
        self,
        results: list[TurnResult],
        gate: asyncio.Event | None = None,
        raises: Exception | None = None,
    ) -> None:
        self.results = list(results)
        self.gate = gate
        self.raises = raises
        self.sent: list[str] = []
        self.answered: list[tuple[str, bool, str | None]] = []
        self.cancelled: list[str] = []
        self.handed: list[dict[str, Any]] = []
        self.cancel_handed: list[dict[str, Any]] = []
        self.checks: list[TurnResult | Exception] = []
        self.checked: list[dict[str, Any]] = []
        self.payloads: list[dict[str, Any] | None] = []
        self.events: list[JobEvent | None] = []

    async def _next(self) -> TurnResult:
        if self.gate is not None:
            await self.gate.wait()
        if self.raises is not None:
            raise self.raises
        return self.results.pop(0)

    async def send(
        self,
        agent: Any,
        task: BackendTask,
        text: str,
        *,
        progress: Progress | None = None,
    ) -> TurnResult:
        self.sent.append(text)
        self.handed.append(dict(task.backend_state))
        return await self._next()

    async def answer(
        self,
        agent: Any,
        task: BackendTask,
        answers: Mapping[str, bool | str],
        reason: str | None,
        *,
        progress: Progress | None = None,
    ) -> TurnResult:
        self.answered.extend((key, value, reason) for key, value in answers.items())
        return await self._next()

    async def cancel(self, agent: Any, task: BackendTask) -> None:
        self.cancelled.append(task.task_id)
        self.cancel_handed.append(dict(task.backend_state))

    async def check(
        self,
        agent: Any,
        task: BackendTask,
        payload: Mapping[str, Any] | None = None,
    ) -> TurnResult:
        self.checked.append(dict(task.backend_state))
        self.payloads.append(None if payload is None else dict(payload))
        if self.gate is not None:
            await self.gate.wait()
        checked = self.checks.pop(0)
        if isinstance(checked, Exception):
            raise checked
        return checked

    def event(self, entry: Any, body: Mapping[str, Any]) -> JobEvent | None:
        return self.events.pop(0)
