"""A hooked session's state file (MBR-21): one per session, ``0600`` in ``0700``.

``<root>/<harness>/<session_id>.json``. A hook is a new process on every event, so what
the next one needs (the member's key, when the last heartbeat was, mail shown but not
yet acknowledged) lives here. A file is written whole (a temp file, then ``os.replace``)
and never followed through a symlink. A joined member's token is never written: the
environment has it.
"""

from __future__ import annotations

import os
import re
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
OWED_MAX = 1000


class SessionState(BaseModel):
    """What one session's hooks remember between events."""

    model_config = ConfigDict(extra="ignore")

    session_id: str
    tenant: str | None = None
    address: str | None = None
    member_key: str | None = None
    member_token: str | None = Field(None, repr=False)
    joined: bool = False
    title: str = ""
    beat_at: float = 0
    quiet_until: float = 0
    told: bool = False
    lost: bool = False
    owed: list[str] = []

    def owe(self, ids: list[str]) -> None:
        """Remember acks that failed, keeping the newest ``OWED_MAX``."""
        self.owed = [*self.owed, *ids][-OWED_MAX:]


def state_root(environ: Mapping[str, str]) -> Path:
    """``$XDG_STATE_HOME/hotline/hooks``, else ``~/.local/state/hotline/hooks``."""
    base = environ.get("XDG_STATE_HOME")
    if base:
        return Path(base) / "hotline" / "hooks"
    return Path.home() / ".local/state/hotline/hooks"


class StateFile:
    """The state files of one harness's sessions under ``root``."""

    def __init__(self, root: Path, harness: str) -> None:
        self._root = root
        self._dir = root / harness

    def path(self, session_id: str) -> Path:
        """The file of ``session_id``; ``ValueError`` for an unsafe id."""
        if not SESSION_ID.fullmatch(session_id):
            raise ValueError("unsafe session id")
        return self._dir / f"{session_id}.json"

    def load(self, session_id: str) -> SessionState | None:
        """The saved state, or None: missing, a link, corrupt or another's."""
        path = self.path(session_id)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as handle:
                state = SessionState.model_validate_json(handle.read())
        except (OSError, ValidationError):
            return None
        return state if state.session_id == session_id else None

    def save(self, state: SessionState) -> None:
        """Write the state whole; ``OSError`` when it can't be written or is a link."""
        path = self.path(state.session_id)
        for directory in (self._root, self._dir):
            directory.mkdir(mode=0o700, exist_ok=True, parents=directory is self._root)
        self._dir.chmod(0o700)
        try:
            if stat.S_ISLNK(os.lstat(path).st_mode):
                raise OSError("the state file is a symlink")
        except FileNotFoundError:
            pass
        fd, temp = tempfile.mkstemp(dir=self._dir, prefix=".state-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(state.model_dump_json())
            Path(temp).chmod(0o600)
            Path(temp).replace(path)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise

    def delete(self, session_id: str) -> None:
        """Remove the file; a missing one is fine."""
        self.path(session_id).unlink(missing_ok=True)
