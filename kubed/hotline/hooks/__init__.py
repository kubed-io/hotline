"""``hotline hook <harness> <event>``: a coding session being a member through its
harness's hooks (MBR-6, MBR-8, MBR-16, MBR-19, MBR-21)."""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TextIO

from pydantic import ValidationError

from ..member_cli import (
    NO_TRANSPORT,
    TENANT_VAR,
    HttpTransport,
    Refused,
    Usage,
    _tenant,
    _transport,
)
from .claude import ClaudeInput
from .session import HOOK_TIMEOUT, MemberSession
from .state import SessionState, StateFile
from .state import state_root as default_root

USAGE = (
    "hotline hook claude "
    "SessionStart|UserPromptSubmit|PostToolBatch|Stop|SessionEnd   "
    "(the event's JSON on stdin)"
)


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
    from .claude import EVENTS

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
        asyncio.run(
            _pass(
                event,
                hook,
                environ,
                sys.stdout if stdout is None else stdout,
                state_root,
                client_factory,
                members_of,
                mail_of,
                now,
            )
        )
    except (Refused, Usage) as refusal:
        # A fixed text, never a value; no transport at all is silent (MBR-19).
        if str(refusal) != NO_TRANSPORT:
            print(f"hotline hook: {refusal}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - a hook never breaks its session
        print(f"hotline hook: failed ({type(exc).__name__})", file=sys.stderr)
    return 0


async def _pass(
    event: str,
    hook: ClaudeInput,
    environ: Mapping[str, str],
    out: TextIO,
    root: Path | None,
    client_factory: Callable[..., object] | None,
    members_of: Callable[..., object] | None,
    mail_of: Callable[..., object] | None,
    now: Callable[[], float],
) -> None:
    """One pass: load the state, handle the event, write stdout, settle, save."""
    from . import claude

    tenant = _tenant(environ.get(TENANT_VAR), TENANT_VAR)
    transport = _transport(
        environ, client_factory, members_of, mail_of, None, tenant, HOOK_TIMEOUT
    )
    try:
        files = StateFile(root or default_root(environ), "claude")
        state = files.load(hook.session_id) or SessionState(
            session_id=hook.session_id, tenant=tenant
        )
        session = MemberSession(transport, files, state, environ, now)
        outcome = await claude.handle(event, hook, session)
        if outcome.stdout:
            print(outcome.stdout, file=out, flush=True)
        if outcome.settle:
            await outcome.settle()
        session.save()
    finally:
        if isinstance(transport, HttpTransport):
            transport.close()
