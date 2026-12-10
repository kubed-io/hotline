"""``hotline hook <harness> <event>``: a coding session being a member through its
harness's hooks (MBR-6, MBR-8, MBR-16, MBR-19, MBR-21)."""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import NoReturn, TextIO

from pydantic import ValidationError

from ..member_cli import (
    NO_TRANSPORT,
    TENANT_VAR,
    HttpTransport,
    Refused,
    Transport,
    Usage,
    _tenant,
    _transport,
)
from .claude import EVENTS, ClaudeInput
from .session import (
    HOOK_BUDGET,
    HOOK_TIMEOUT,
    LEAVE_TIMEOUT,
    MEMBER_VAR,
    NO_CREDENTIALS,
    QUIET_FOR,
    MemberSession,
)
from .state import SessionState, StateFile
from .state import state_root as default_root

USAGE = (
    "hotline hook claude "
    "SessionStart|UserPromptSubmit|PostToolBatch|Stop|SessionEnd   "
    "(the event's JSON on stdin)"
)


def _refuse(_message: str) -> NoReturn:
    """A bad command line: the usage on stderr, exit 1, never 2 (2 blocks a ``Stop``
    or a prompt)."""
    print(USAGE, file=sys.stderr)
    raise SystemExit(1)


def arguments(parser: argparse.ArgumentParser) -> None:
    """Fills ``parser``, kubed-mcp's for the ``hook`` command or ``run``'s: the
    harness, then the event."""
    parser.usage = USAGE
    parser.error = _refuse  # type: ignore[method-assign]
    parser.add_argument("harness", choices=("claude",))
    parser.add_argument("event", choices=EVENTS)


def run(
    argv: Sequence[str],
    environ: Mapping[str, str],
    **seams: object,
) -> int:
    """``argv`` parsed as kubed-mcp's ``Cli`` parses it, then ``handle``. ``seams``
    are ``handle``'s, for tests."""
    parser = argparse.ArgumentParser(prog="hotline hook", allow_abbrev=False)
    arguments(parser)
    try:
        args = parser.parse_args(list(argv))
    except SystemExit as stop:  # ``--help``, or a bad command line
        return int(stop.code or 0)
    return handle(args.event, environ, **seams)  # type: ignore[arg-type]


def handle(
    event: str,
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
    """Run one hook event. Every outcome, including a failure, is exit 0 so a hook
    never breaks the session."""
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
            _bounded(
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
    except TimeoutError:
        print("hotline hook: Hotline did not answer in time", file=sys.stderr)
    except (Refused, Usage) as refusal:
        # A fixed text, never a value; no transport at all is silent (MBR-19).
        if str(refusal) != NO_TRANSPORT:
            print(f"hotline hook: {refusal}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - a hook never breaks its session
        print(f"hotline hook: failed ({type(exc).__name__})", file=sys.stderr)
    return 0


def _resumable(
    saved: SessionState | None, environ: Mapping[str, str], tenant: str | None
) -> SessionState | None:
    """``saved`` when this environment may carry it on, else None (start fresh): a
    state of another tenant, or of a member the job no longer (or newly) names, would
    otherwise stick for the whole session."""
    if saved is None or saved.tenant != tenant:
        return None
    named = environ.get(MEMBER_VAR)
    if saved.member_key and (
        saved.joined != bool(named) or (saved.joined and saved.address != named)
    ):
        return None
    return saved


async def _bounded(*args: object) -> None:
    """``_pass`` within ``HOOK_BUDGET``, whatever the store's own calls do."""
    async with asyncio.timeout(HOOK_BUDGET):
        await _pass(*args)  # type: ignore[arg-type]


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
    """One pass: load the state, handle the event, write stdout, settle, save. The
    state is saved however the pass ends, so what was reached (a registration, the
    time Hotline was found away) is kept."""
    from . import claude

    tenant = _tenant(environ.get(TENANT_VAR), TENANT_VAR)
    transport = _transport(
        environ, client_factory, members_of, mail_of, None, tenant, HOOK_TIMEOUT
    )

    def leaver() -> Transport:
        return _transport(
            environ, client_factory, members_of, mail_of, None, tenant, LEAVE_TIMEOUT
        )

    files = StateFile(root or default_root(environ), "claude")
    state = _resumable(files.load(hook.session_id), environ, tenant) or SessionState(
        session_id=hook.session_id, tenant=tenant
    )
    session = MemberSession(transport, files, state, environ, now, leaver)
    failed = True
    try:
        if state.quiet_until > now():
            # Hotline was found away a moment ago: no call until the minute is up.
            if event == "SessionEnd":
                session.forget()
            failed = False
            return
        state.quiet_until = 0
        outcome = await claude.handle(event, hook, session)
        if outcome.stdout:
            print(outcome.stdout, file=out, flush=True)
        if outcome.settle:
            await outcome.settle()
        failed = False
    except Refused as refusal:
        # Away: unreachable over HTTP (no status) or a store that is down (503).
        if refusal.status in (None, 503) and str(refusal) != NO_CREDENTIALS:
            state.quiet_until = now() + QUIET_FOR
        raise
    except asyncio.CancelledError:  # HOOK_BUDGET ran out: as good as away
        state.quiet_until = now() + QUIET_FOR
        raise
    finally:
        try:
            session.save()
        except OSError:
            if not failed:
                raise  # a failure already on its way is the one to report
        if isinstance(transport, HttpTransport):
            transport.close()
