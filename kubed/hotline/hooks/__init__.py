"""``hotline hook <harness> <event>``: a coding session being a member through its
harness's hooks (MBR-6, MBR-8, MBR-16, MBR-19, MBR-21)."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TextIO

from pydantic import ValidationError

USAGE = (
    "hotline hook claude "
    "SessionStart|UserPromptSubmit|PostToolBatch|Stop|SessionEnd   "
    "(the event's JSON on stdin)"
)


def _handle(event: str, hook: object, **seams: object) -> str | None:
    """The event's stdout, if any. Tasks 4 to 6 fill this in."""
    return None


def run(
    argv: Sequence[str],
    environ: Mapping[str, str],
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    state_root: Path | None = None,
    client_factory: Callable[..., object] | None = None,
    members_of: Callable[..., object] | None = None,
    mail_of: Callable[..., object] | None = None,
    now: Callable[[], float] = time.time,
) -> int:
    """Run one hook event. Exit 1 only for a bad command line; every other outcome,
    including a failure, is exit 0 so a hook never breaks the session."""
    from .claude import EVENTS, ClaudeInput

    args = list(argv)
    if len(args) != 2 or args[0] != "claude" or args[1] not in EVENTS:
        print(USAGE, file=sys.stderr)
        return 1
    event = args[1]
    try:
        raw = (sys.stdin if stdin is None else stdin).read()
        try:
            hook = ClaudeInput.model_validate_json(raw)
        except ValidationError:
            print("hotline hook: the hook input was not understood", file=sys.stderr)
            return 0
        if hook.agent_id:
            return 0
        printed = _handle(
            event,
            hook,
            environ=environ,
            state_root=state_root,
            client_factory=client_factory,
            members_of=members_of,
            mail_of=mail_of,
            now=now,
        )
        if printed:
            print(printed, file=sys.stdout if stdout is None else stdout)
    except Exception as exc:  # noqa: BLE001 - a hook never breaks its session
        print(f"hotline hook: failed ({type(exc).__name__})", file=sys.stderr)
    return 0
