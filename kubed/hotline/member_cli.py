"""``hotline member join|heartbeat|leave``: a job or a session being a member from a
shell (MBR-15, MBR-17, MBR-19, MBR-21).

Two transports with one interface: HTTP at ``HOTLINE_URL``, or, with none and a Redis
store, the store itself through ``Members``. A token is read from the environment only
and written only to ``--env-file`` or, without one, stdout; it is never on a command
line, in a log or in an error. Every refusal's text is fixed: it quotes nothing the
user, the URL or the server sent. Exit codes: 0 done, 1 refused or unreachable, 2 usage.
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import os
import stat
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NoReturn, Protocol
from urllib.parse import quote

import httpx2
from kubed.mcp.store import StoreConflict, StoreUnavailable
from pydantic import ValidationError

from .domain import (
    Heartbeat,
    HotlineError,
    InvalidRequest,
    Joined,
    MemberForbidden,
    MemberNotFound,
    NameTaken,
    Registration,
)
from .workspace import workspace_namespace

TIMEOUT = 10.0
MEMBER_TOKEN = "Hotline-Member-Token"
KEY_VAR = "HOTLINE_MEMBER_KEY"
TOKEN_VAR = "HOTLINE_MEMBER_TOKEN"

# One text per cause, whatever the transport: the status is the cause.
REFUSED: dict[int, str] = {
    400: "Hotline refused the request as invalid.",
    403: "the member's token is not current: its name may have been taken over",
    404: "no such member: it may have expired",
    409: "the name is held by a configured agent, or the member id is bound elsewhere",
    503: "Hotline's store is busy; try again.",
}
NO_TRANSPORT = (
    "no way to reach Hotline: set HOTLINE_URL to its address, or set "
    "STORE_ENGINE=redis (with REDIS_HOST) to act on its store directly"
)
UNREACHABLE = "Hotline is unreachable at HOTLINE_URL"
BAD_HEADER = "HOTLINE_MEMBER_TOKEN or HOTLINE_TOKEN is not a valid header value"

USAGE = (
    "hotline member join --name NAME [--namespace NS] [--label KEY=VALUE]... "
    "[--harness H] [--env-file PATH]\n"
    "hotline member heartbeat [--title T] [--status online|busy]\n"
    "hotline member leave"
)


class Usage(Exception):
    """A usage error: exit 2 with the text on stderr."""


class Refused(Exception):
    """A refusal or an unreachable Hotline: exit 1 with a fixed text."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse echoes what it didn't understand, which may be a token typed as a
        # flag's value: say only that it didn't.
        for echoing in ("unrecognized arguments", "invalid choice", "ambiguous option"):
            if echoing in message:
                message = echoing
        raise Usage(f"{self.prog}: {message}")


def _label(text: str) -> tuple[str, str]:
    key, sep, value = text.partition("=")
    if not sep or not key:
        raise argparse.ArgumentTypeError("must be KEY=VALUE")
    return key, value


def _status(text: str) -> str:
    if text not in ("online", "busy"):
        raise argparse.ArgumentTypeError("must be online or busy")
    return text


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="hotline member", usage=USAGE, allow_abbrev=False)
    commands = parser.add_subparsers(
        dest="command", required=True, parser_class=_Parser
    )
    commands.add_parser = functools.partial(commands.add_parser, allow_abbrev=False)
    join = commands.add_parser("join", help="make NS/NAME a present member")
    join.add_argument("--namespace")
    join.add_argument("--name", required=True)
    join.add_argument("--label", action="append", type=_label, default=[])
    join.add_argument("--harness")
    join.add_argument("--env-file", type=Path)
    beat = commands.add_parser("heartbeat", help="refresh the member's presence")
    beat.add_argument("--title")
    beat.add_argument("--status", type=_status)
    commands.add_parser("leave", help="end the member's presence")
    return parser


class Transport(Protocol):
    async def register(self, reg: Registration) -> Joined: ...
    async def heartbeat(self, key: str, token: str, change: Heartbeat) -> None: ...
    async def leave(self, key: str, token: str) -> None: ...


ClientFactory = Callable[..., httpx2.Client]
MembersOf = Callable[[], Awaitable[Any]]


class HttpTransport:
    """The member routes over HTTP. Its methods are ``async`` to match the direct
    transport; the client is synchronous."""

    def __init__(self, url: str, token: str | None, factory: ClientFactory) -> None:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._client = factory(
            base_url=url, headers=headers, timeout=TIMEOUT, follow_redirects=False
        )

    def _call(self, method: str, path: str, token: str | None = None, **kw: Any) -> Any:
        headers = {MEMBER_TOKEN: token} if token else {}
        try:
            with self._client as client:
                reply = client.request(method, path, headers=headers, **kw)
        except UnicodeEncodeError:
            raise Refused(BAD_HEADER) from None
        except (httpx2.HTTPError, httpx2.InvalidURL):
            raise Refused(UNREACHABLE) from None
        if reply.status_code in REFUSED:
            raise Refused(REFUSED[reply.status_code])
        if reply.status_code not in (200, 204):
            raise Refused(
                f"Hotline answered with an unexpected status {reply.status_code}"
            )
        return reply

    async def register(self, reg: Registration) -> Joined:
        reply = self._call(
            "POST", "/members/register", json=reg.model_dump(exclude_none=True)
        )
        try:
            return Joined.model_validate(reply.json())
        except (ValueError, ValidationError):
            raise Refused("Hotline's answer to the join was not understood") from None

    async def heartbeat(self, key: str, token: str, change: Heartbeat) -> None:
        body = change.model_dump(exclude_none=True)
        self._call(
            "POST", f"/members/{quote(key, safe='')}/heartbeat", token, json=body
        )

    async def leave(self, key: str, token: str) -> None:
        self._call("DELETE", f"/members/{quote(key, safe='')}", token)


# A refusal's type to its status: the first match wins.
_STATUS: tuple[tuple[type[Exception], int], ...] = (
    (MemberNotFound, 404),
    (MemberForbidden, 403),
    (NameTaken, 409),
    (InvalidRequest, 400),
    (ValidationError, 400),
    (StoreConflict, 503),
    (StoreUnavailable, 503),
)


class DirectTransport:
    """``Members`` on the store, for a deployment with no HTTP server (MBR-19)."""

    def __init__(
        self, environ: Mapping[str, str], members_of: MembersOf | None
    ) -> None:
        self._environ = environ
        self._members_of = members_of

    async def _members(self) -> Any:
        if self._members_of is not None:
            return await self._members_of()
        from kubed.mcp import load_config

        from .hub import Members
        from .main import build, components

        try:
            loaded = load_config(
                components=components(), argv=[], environ=self._environ
            )
        except ValueError:
            raise Refused("the store's configuration does not load") from None
        return await build(loaded).resolve(Members)

    async def _do(self, act: Callable[[Any], Awaitable[Any]]) -> Any:
        try:
            return await act(await self._members())
        except (HotlineError, ValidationError, StoreConflict, StoreUnavailable) as e:
            for kind, status in _STATUS:
                if isinstance(e, kind):
                    raise Refused(REFUSED[status]) from None
            raise Refused("the store refused the request") from None
        except OSError:
            raise Refused("the store is unreachable") from None

    async def register(self, reg: Registration) -> Joined:
        return await self._do(lambda m: m.register(reg))

    async def heartbeat(self, key: str, token: str, change: Heartbeat) -> None:
        await self._do(lambda m: m.heartbeat(key, token, change))

    async def leave(self, key: str, token: str) -> None:
        await self._do(lambda m: m.leave(key, token))


def _transport(
    environ: Mapping[str, str],
    factory: ClientFactory | None,
    members_of: MembersOf | None,
) -> Transport:
    url = environ.get("HOTLINE_URL")
    if url:
        try:
            return HttpTransport(
                url, environ.get("HOTLINE_TOKEN") or None, factory or httpx2.Client
            )
        except UnicodeEncodeError:
            raise Refused(BAD_HEADER) from None
        except (httpx2.InvalidURL, ValueError):
            raise Refused(UNREACHABLE) from None
    if members_of is not None or environ.get("STORE_ENGINE") == "redis":
        return DirectTransport(environ, members_of)
    raise Refused(NO_TRANSPORT)


def _invalid(error: ValidationError) -> Usage:
    """Each error's field and message, never its input."""
    parts = []
    for found in error.errors(include_input=False, include_url=False):
        where = ".".join(str(p) for p in found["loc"])
        parts.append(f"{where}: {found['msg']}" if where else found["msg"])
    return Usage("; ".join(parts) or "the arguments are not valid")


def _credentials(environ: Mapping[str, str]) -> tuple[str, str]:
    key, token = environ.get(KEY_VAR), environ.get(TOKEN_VAR)
    if not key or not token:
        raise Usage(f"{KEY_VAR} and {TOKEN_VAR} must be set in the environment")
    return key, token


def _open_env(path: Path) -> int:
    """The env file, open for appending and checked, before anything is joined: never
    through a link, a regular file of ours, and ``0600`` whatever it was."""
    try:
        fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        raise Refused("the env file could not be opened") from None
    try:
        found = os.fstat(fd)
        if not stat.S_ISREG(found.st_mode) or found.st_uid != os.geteuid():
            raise Refused("the env file is not a regular file of yours")
        if found.st_mode & 0o077:
            os.fchmod(fd, 0o600)
    except (Refused, OSError) as error:
        os.close(fd)
        if isinstance(error, Refused):
            raise
        raise Refused("the env file could not be opened") from None
    return fd


def _append_env(fd: int, joined: Joined) -> None:
    """Appends the three lines through ``fd``, which this closes."""
    text = (
        f"HOTLINE_MEMBER={joined.address}\n{KEY_VAR}={joined.member_key}\n"
        f"{TOKEN_VAR}={joined.member_token}\n"
    )
    try:
        with os.fdopen(fd, "r+b") as out:
            size = out.seek(0, os.SEEK_END)
            if size:
                out.seek(size - 1)
                if out.read(1) != b"\n":
                    text = "\n" + text
            out.write(text.encode())
    except OSError:
        raise Refused("the env file could not be written") from None


async def _execute(
    args: argparse.Namespace,
    environ: Mapping[str, str],
    cwd: Path,
    transport: Transport,
) -> None:
    if args.command == "join":
        try:
            reg = Registration(
                namespace=args.namespace or workspace_namespace(cwd, environ),
                name=args.name,
                harness=args.harness,
                labels=dict(args.label),
            )
        except ValidationError as error:
            raise _invalid(error) from None
        fd = _open_env(args.env_file) if args.env_file else None
        try:
            joined = await transport.register(reg)
        except BaseException:
            if fd is not None:
                os.close(fd)
            raise
        print(f"HOTLINE_MEMBER={joined.address}")
        if fd is not None:
            _append_env(fd, joined)
        else:
            print(f"{KEY_VAR}={joined.member_key}")
            print(f"{TOKEN_VAR}={joined.member_token}")
        return
    key, token = _credentials(environ)
    if args.command == "heartbeat":
        try:
            change = Heartbeat(title=args.title, status=args.status)
        except ValidationError as error:
            raise _invalid(error) from None
        await transport.heartbeat(key, token, change)
    else:
        await transport.leave(key, token)


def run(
    argv: Sequence[str],
    environ: Mapping[str, str],
    cwd: Path | None = None,
    *,
    client_factory: ClientFactory | None = None,
    members_of: MembersOf | None = None,
) -> int:
    """The ``member`` subcommands. ``client_factory`` and ``members_of`` are the seams
    tests use for the two transports; nothing else reads them."""
    try:
        args = _parser().parse_args(list(argv))
        if args.command != "join":
            _credentials(environ)
        transport = _transport(environ, client_factory, members_of)
        asyncio.run(_execute(args, environ, cwd or Path.cwd(), transport))
    except SystemExit as stop:  # ``--help``
        return int(stop.code or 0)
    except Usage as error:
        print(error, file=sys.stderr)
        return 2
    except Refused as error:
        print(f"hotline member: {error}", file=sys.stderr)
        return 1
    return 0
