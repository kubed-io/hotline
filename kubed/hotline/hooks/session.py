"""A coding session as a member, harness-neutral (MBR-8, MBR-16, MBR-22).

``MemberSession`` binds a joined member (``HOTLINE_MEMBER``) or registers the session
under its own name, and heartbeats it. Each hook is a new process, so it works on the
``SessionState`` the last one left. A harness's hooks (``claude.py``) ask it what to
show; nothing here prints.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ..domain import Heartbeat, Registration
from ..member_cli import KEY_VAR, TOKEN_VAR, HttpTransport, Refused, Transport
from ..workspace import workspace_namespace
from .claude import LOST, MOVED, YOU_ARE
from .state import SessionState, StateFile

BEAT_EVERY = 60
QUIET_FOR = 60
HOOK_TIMEOUT = 2.0
LEAVE_TIMEOUT = 1.0
HOOK_BUDGET = 8.0
TAKE_COUNT = 10

MEMBER_VAR = "HOTLINE_MEMBER"
HARNESS = "claude"
NO_CREDENTIALS = f"{MEMBER_VAR} is set without {KEY_VAR} and {TOKEN_VAR}"


@dataclass
class Outcome:
    """What an event hands ``run``: the stdout to write, then the work to settle once
    it is written (the ack)."""

    stdout: str | None
    settle: Callable[[], Awaitable[None]] | None = None


class MemberSession:
    """One session's membership: attach, heartbeat, save."""

    def __init__(
        self,
        transport: Transport,
        files: StateFile,
        state: SessionState,
        environ: Mapping[str, str],
        now: Callable[[], float],
        leaver: Callable[[], Transport] | None = None,
    ) -> None:
        self._transport = transport
        self._leaver = leaver
        self._ended = False
        self._files = files
        self._environ = environ
        self._now = now
        self.state = state
        self._taken: list[str] = []

    @property
    def member_id(self) -> str:
        return f"{HARNESS}:{self.state.session_id}"

    @property
    def taken(self) -> list[str]:
        """The ids ``take`` last took: what ``settle`` acks."""
        return self._taken

    @property
    def joined(self) -> bool:
        return bool(self._environ.get(MEMBER_VAR))

    @property
    def name(self) -> str:
        """The member's name, without its namespace."""
        return (self.state.address or "").rpartition("/")[2]

    def _credentials(self) -> tuple[str, str]:
        """The key and token this session acts with: the job's environment for a
        joined member, the state file for a self-registered one."""
        if self.joined:
            key, token = self._environ.get(KEY_VAR), self._environ.get(TOKEN_VAR)
        else:
            key, token = self.state.member_key, self.state.member_token
        if not key or not token:
            raise Refused(NO_CREDENTIALS if self.joined else "no member key")
        return key, token

    async def attach(self, cwd: Path, title: str | None) -> list[str]:
        """Bind or register on first contact; a held member heartbeats. The notices
        to show: ``YOU_ARE`` when the session is new to its member, ``LOST`` once
        when a joined member was taken over, ``MOVED`` when a registration changed
        address."""
        state = self.state
        title = self._clean(title)
        if state.lost:
            return []
        if state.member_key:
            return await self._beat(cwd, title)
        # Hotline may be away: keep the title for the event that finds it back.
        if title:
            state.title = title
        return await self._first(cwd, title or state.title or None)

    async def beat(self, title: str | None, cwd: Path | None = None) -> list[str]:
        """A heartbeat when one is due (``BEAT_EVERY``) or the title changed; the
        notices as ``attach``."""
        state = self.state
        title = self._clean(title)
        if state.lost or not state.member_key:
            return []
        renamed = bool(title) and title != state.title
        if not renamed and self._now() - state.beat_at < BEAT_EVERY:
            return []
        return await self._beat(cwd or Path.cwd(), title)

    async def take(self) -> list[dict[str, Any]]:
        """Up to ``TAKE_COUNT`` messages to show now. Mail already shown whose ack
        failed (``owed``) is held back: ``settle`` acks it without showing it again.
        Nothing is acked here, so a write that fails loses nothing (MBR-4)."""
        state = self.state
        if state.lost or not state.member_key:
            return []
        key, token = self._credentials()
        taken = await self._transport.take(key, token, TAKE_COUNT, 0)
        self._taken = [m["id"] for m in taken]
        return [m for m in taken if m["id"] not in state.owed]

    async def settle(self, shown: list[str], taken: list[str]) -> None:
        """Ack ``taken``, after the text of ``shown`` is out. A failed ack owes
        ``shown`` (the retake is acked without being shown again); one that
        worked clears what was owed."""
        if not taken:
            return
        state = self.state
        key, token = self._credentials()
        try:
            await self._transport.ack(key, token, taken)
        except Refused:
            state.owe(shown)
            return
        except BaseException:  # the budget, or anything unexpected: owed all the same
            state.owe(shown)
            raise
        state.owed = [i for i in state.owed if i not in taken]

    def forget(self) -> None:
        """The session is over: ``save`` removes its state file."""
        self._ended = True

    async def leave(self) -> None:
        """End the session: a self-registered member leaves, on a transport of its own
        bound by ``LEAVE_TIMEOUT``; a joined member never does, its job's ``member
        leave`` owns it. Either way the state file goes with ``save``. A member
        already gone or taken over (403, 404) is nothing to report."""
        state = self.state
        self.forget()
        if self.joined or state.joined or not state.member_key:
            return
        key, token = self._credentials()
        transport = self._leaver() if self._leaver else self._transport
        try:
            await transport.leave(key, token)
        except Refused as refusal:
            if refusal.status not in (403, 404):
                raise
        finally:
            if transport is not self._transport and isinstance(
                transport, HttpTransport
            ):
                transport.close()

    def save(self) -> None:
        """Write the state; after ``leave``, remove it."""
        if self._ended:
            self._files.delete(self.state.session_id)
        else:
            self._files.save(self.state)

    async def _first(self, cwd: Path, title: str | None) -> list[str]:
        if not self.joined:
            return await self._register(cwd, title)
        address = self._environ[MEMBER_VAR]
        key, token = self._credentials()  # refuses a joined member with none
        change = Heartbeat(member_id=self.member_id, title=title)
        try:
            await self._transport.heartbeat(key, token, change)
        except Refused as refusal:
            return self._refused(refusal, address)
        self.state.address, self.state.member_key = address, key
        self.state.joined = True
        self._beaten(title)
        return [YOU_ARE.format(address=address)]

    async def _beat(self, cwd: Path, title: str | None) -> list[str]:
        if not self.joined and title and title != self.state.title:
            # A new title is a new address (MBR-1): registering again says which.
            return await self._register(cwd, title, moved=True)
        key, token = self._credentials()
        change = Heartbeat(title=title if title != self.state.title else None)
        try:
            await self._transport.heartbeat(key, token, change)
        except Refused as refusal:
            if not self.joined and refusal.status in (403, 404):
                return await self._register(cwd, title, moved=True)
            return self._refused(refusal, self.state.address or "")
        self._beaten(title)
        return []

    def _refused(self, refusal: Refused, address: str) -> list[str]:
        """A joined member that is no longer ours (MBR-22): ``LOST`` once, then no
        call again this session. A bind to a ``member_id`` held elsewhere is quiet."""
        if refusal.status == 403:
            self.state.lost = True
            self.state.address = address
            return [LOST.format(address=address)]
        if refusal.status == 409:
            self.state.lost = True
            return []
        raise refusal

    async def _register(
        self, cwd: Path, title: str | None, moved: bool = False
    ) -> list[str]:
        """Register this session by its name; a ``member_id`` already held keeps its
        key and name and gets a new token. ``moved`` is a registration again, which
        tells the session only when its address changed."""
        fields: dict[str, Any] = {
            "member_id": self.member_id,
            "harness": HARNESS,
            "namespace": workspace_namespace(cwd, self._environ),
        }
        reg = Registration(title=title or "", **fields)
        joined = await self._transport.register(reg)
        state = self.state
        before = state.address
        state.address, state.member_key = joined.address, joined.member_key
        state.member_token, state.joined = joined.member_token, False
        self._beaten(title)
        if not moved:
            return [YOU_ARE.format(address=joined.address)]
        if before and before != joined.address:
            return [MOVED.format(address=joined.address)]
        return []

    def _beaten(self, title: str | None) -> None:
        self.state.beat_at = self._now()
        if title:
            self.state.title = title

    @staticmethod
    def _clean(title: str | None) -> str | None:
        """``title``, or None for one Hotline would refuse (too long, a control
        character): it names nothing, and MBR-1's derivation does, as for a session
        with no title."""
        try:
            Heartbeat(title=title or None)
        except ValidationError:
            return None
        return title or None
