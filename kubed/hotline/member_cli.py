"""``hotline member join|heartbeat|leave|take|ack|send``: a job or a session being a
member from a shell (MBR-4, MBR-15, MBR-17, MBR-19, MBR-21).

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
import json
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
    DEFAULT_TENANT,
    AgentOffline,
    ContextBusy,
    ContextNotFound,
    Heartbeat,
    HotlineError,
    InvalidRequest,
    Joined,
    MemberForbidden,
    MemberNotFound,
    NameTaken,
    NoScheduler,
    Registration,
    UnknownAgent,
    slug_refusal,
    tenant_slug,
)
from .workspace import workspace_namespace

TIMEOUT = 10.0
MEMBER_TOKEN = "Hotline-Member-Token"
KEY_VAR = "HOTLINE_MEMBER_KEY"
TOKEN_VAR = "HOTLINE_MEMBER_TOKEN"
TENANT_VAR = "HOTLINE_TENANT"
TENANT_HEADER = "Hotline-Tenant"

# One text per cause, whatever the transport: the status is the cause.
REFUSED: dict[int, str] = {
    400: "Hotline refused the request as invalid.",
    401: "the gateway refused the call: set HOTLINE_TOKEN to a credential it takes",
    403: "the member's token is not current: its name may have been taken over",
    404: "no such member, agent or conversation: a member may have expired",
    409: "the name is held by a configured agent, or the member id is bound elsewhere",
    503: "Hotline's store is busy; try again.",
}
# A 403 or 404 whose body is not a Hotline route's ``{error, detail}``: something in
# front of Hotline answered, so it says nothing of the member.
FOREIGN: dict[int, str] = {
    403: "the gateway refused the call: HOTLINE_TOKEN may not reach Hotline",
    404: "nothing at HOTLINE_URL answered as Hotline: check HOTLINE_URL",
}
STORE_AWAY = "Hotline's store can't be reached; try again."
NO_TEXT = "the message text is blank"
UNREAD = "the message could not be read from stdin"
# A refusal's ``error`` code, where it says more than its status does.
REFUSED_CODE: dict[str, str] = {
    "unknown_agent": "no such agent",
    "context_not_found": "no such conversation with that agent",
    "agent_offline": "the agent is offline",
    "context_busy": "the conversation is busy with an earlier task",
}
NO_SERVER = (
    "this send needs Hotline's server, to time the mail or run the agent: set "
    "HOTLINE_URL to its address"
)
UNWRITABLE = "the mail could not be written to the output"
NO_TRANSPORT = (
    "no way to reach Hotline: set HOTLINE_URL to its address, or set "
    "STORE_ENGINE=redis (with REDIS_HOST) to act on its store directly"
)
UNREACHABLE = "Hotline is unreachable at HOTLINE_URL"
BAD_HEADER = "HOTLINE_MEMBER_TOKEN or HOTLINE_TOKEN is not a valid header value"

USAGE = (
    "hotline member join --name NAME [--namespace NS] [--label KEY=VALUE]... "
    "[--harness H] [--tenant T] [--env-file PATH]\n"
    "hotline member heartbeat [--title T] [--status online|busy]\n"
    "hotline member leave\n"
    "hotline member take [--count N] [--wait SECONDS]\n"
    "hotline member ack ID...\n"
    "hotline member send TO TEXT   (TEXT of - reads stdin)"
)


class Usage(Exception):
    """A usage error: exit 2 with the text on stderr."""


class Refused(Exception):
    """A refusal or an unreachable Hotline: exit 1 with a fixed text. ``status`` is
    the HTTP status or the direct refusal's mapped one; None when Hotline was
    unreachable, there was no transport, its answer was not understood, or a 403 or
    404 was not Hotline's (``FOREIGN``)."""

    def __init__(self, text: str, status: int | None = None) -> None:
        super().__init__(text)
        self.status = status


def _refuse(parser: argparse.ArgumentParser, message: str) -> NoReturn:
    """A usage error: exit 2 with one line on stderr. argparse echoes what it didn't
    understand, which may be a token typed as a flag's value: say only that it
    didn't."""
    for echoing in ("unrecognized arguments", "invalid choice", "ambiguous option"):
        if echoing in message:
            message = echoing
    print(f"{parser.prog}: {message}", file=sys.stderr)
    raise SystemExit(2)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        _refuse(self, message)


def _label(text: str) -> tuple[str, str]:
    key, sep, value = text.partition("=")
    if not sep or not key:
        raise argparse.ArgumentTypeError("must be KEY=VALUE")
    return key, value


def _status(text: str) -> str:
    if text not in ("online", "busy"):
        raise argparse.ArgumentTypeError("must be online or busy")
    return text


def _count(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a whole number") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def _seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number") from None
    if not 0 <= value < float("inf"):
        raise argparse.ArgumentTypeError("must be 0 or more")
    return value


def arguments(parser: argparse.ArgumentParser) -> None:
    """Fills ``parser``, kubed-mcp's for the ``member`` command or ``_parser``'s, with
    the subcommands. Its usage errors are the subcommands': exit 2, nothing echoed."""
    parser.usage = USAGE
    parser.error = functools.partial(_refuse, parser)  # type: ignore[method-assign]
    commands = parser.add_subparsers(
        dest="command", required=True, parser_class=_Parser
    )
    commands.add_parser = functools.partial(commands.add_parser, allow_abbrev=False)
    join = commands.add_parser("join", help="make NS/NAME a present member")
    join.add_argument("--namespace")
    join.add_argument("--name", required=True)
    join.add_argument("--label", action="append", type=_label, default=[])
    join.add_argument("--accepts", action="append", default=[])
    join.add_argument("--harness")
    join.add_argument("--tenant")
    join.add_argument("--env-file", type=Path)
    beat = commands.add_parser("heartbeat", help="refresh the member's presence")
    beat.add_argument("--title")
    beat.add_argument("--status", type=_status)
    commands.add_parser("leave", help="end the member's presence")
    take = commands.add_parser("take", help="print the member's mail, then ack it")
    take.add_argument("--count", type=_count, default=10)
    take.add_argument("--wait", type=_seconds, default=0)
    ack = commands.add_parser("ack", help="acknowledge messages by id")
    ack.add_argument("ids", nargs="+", metavar="ID")
    say = commands.add_parser("send", help="send a message as the member")
    say.add_argument("to", metavar="TO")
    say.add_argument("text", metavar="TEXT")
    say.add_argument("--context-id")


def _parser() -> argparse.ArgumentParser:
    """The ``member`` parser outside kubed-mcp's ``Cli``, as ``run`` parses."""
    parser = argparse.ArgumentParser(prog="hotline member", allow_abbrev=False)
    arguments(parser)
    return parser


class Transport(Protocol):
    async def register(self, reg: Registration) -> Joined: ...
    async def heartbeat(self, key: str, token: str, change: Heartbeat) -> None: ...
    async def leave(self, key: str, token: str) -> None: ...
    async def take(
        self, key: str, token: str, count: int, wait: float
    ) -> list[dict[str, Any]]: ...
    async def ack(self, key: str, token: str, ids: list[str]) -> int: ...
    async def send(
        self, key: str, token: str, to: str, text: str, context_id: str | None
    ) -> dict[str, str]: ...


ClientFactory = Callable[..., httpx2.Client]
MembersOf = Callable[[], Awaitable[Any]]
MailOf = Callable[[], Awaitable[Any]]


class HttpTransport:
    """The member routes over HTTP. Its methods are ``async`` to match the direct
    transport; the client is synchronous."""

    def __init__(
        self,
        url: str,
        token: str | None,
        factory: ClientFactory,
        tenant: str | None = None,
        timeout: float = TIMEOUT,
    ) -> None:
        self._tenant = tenant
        self._timeout = timeout
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._client = factory(
            base_url=url, headers=headers, timeout=timeout, follow_redirects=False
        )

    def close(self) -> None:
        self._client.close()

    def _call(
        self,
        method: str,
        path: str,
        token: str | None = None,
        **kw: Any,
    ) -> Any:
        headers = {MEMBER_TOKEN: token} if token else {}
        if self._tenant is not None:
            headers[TENANT_HEADER] = self._tenant
        try:
            reply = self._client.request(method, path, headers=headers, **kw)
        except UnicodeEncodeError:
            raise Refused(BAD_HEADER) from None
        except (httpx2.HTTPError, httpx2.InvalidURL):
            raise Refused(UNREACHABLE) from None
        if reply.status_code in FOREIGN and not self._hotlines(reply):
            raise Refused(FOREIGN[reply.status_code])
        if reply.status_code in REFUSED:
            raise Refused(self._refusal(reply), reply.status_code)
        if reply.status_code not in (200, 204):
            raise Refused(
                f"Hotline answered with an unexpected status {reply.status_code}"
            )
        return reply

    @staticmethod
    def _hotlines(reply: httpx2.Response) -> bool:
        """Whether the body is a Hotline route's refusal, ``{error, detail}``."""
        try:
            body = reply.json()
        except ValueError:
            return False
        return (
            isinstance(body, dict)
            and isinstance(body.get("error"), str)
            and isinstance(body.get("detail"), str)
        )

    @staticmethod
    def _refusal(reply: httpx2.Response) -> str:
        """The fixed text for the body's ``error`` code, else for the status."""
        try:
            code = reply.json()["error"]
        except (ValueError, KeyError, TypeError):
            code = None
        if isinstance(code, str) and code in REFUSED_CODE:
            return REFUSED_CODE[code]
        return REFUSED[reply.status_code]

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

    async def take(
        self, key: str, token: str, count: int, wait: float
    ) -> list[dict[str, Any]]:
        reply = self._call(
            "POST",
            f"/members/{quote(key, safe='')}/inbox/take",
            token,
            json={"count": count, "wait": wait},
            timeout=self._timeout + wait,  # a long poll outlasts the usual bound
        )
        if reply.status_code == 204:
            return []
        try:
            return list(reply.json()["messages"])
        except (ValueError, KeyError, TypeError):
            raise Refused("Hotline's answer to the take was not understood") from None

    async def ack(self, key: str, token: str, ids: list[str]) -> int:
        reply = self._call(
            "POST",
            f"/members/{quote(key, safe='')}/inbox/ack",
            token,
            json={"ids": ids},
        )
        try:
            return int(reply.json()["acked"])
        except (ValueError, KeyError, TypeError):
            raise Refused("Hotline's answer to the ack was not understood") from None

    async def send(
        self, key: str, token: str, to: str, text: str, context_id: str | None
    ) -> dict[str, str]:
        body = {"to": to, "text": text}
        if context_id is not None:
            body["context_id"] = context_id
        reply = self._call(
            "POST", f"/members/{quote(key, safe='')}/send", token, json=body
        )
        try:
            sent = reply.json()
            return {"task_id": str(sent["task_id"]), "state": str(sent["state"])}
        except (ValueError, KeyError, TypeError):
            raise Refused("Hotline's answer to the send was not understood") from None


# A refusal's type to its status: the first match wins.
_STATUS: tuple[tuple[type[Exception], int], ...] = (
    (MemberNotFound, 404),
    (MemberForbidden, 403),
    (NameTaken, 409),
    (InvalidRequest, 400),
    (ValidationError, 400),
    (StoreConflict, 503),
)


_DIRECT_TEXT: tuple[tuple[type[Exception], str], ...] = (
    (UnknownAgent, REFUSED_CODE["unknown_agent"]),
    (ContextNotFound, REFUSED_CODE["context_not_found"]),
    (AgentOffline, REFUSED_CODE["agent_offline"]),
    (ContextBusy, REFUSED_CODE["context_busy"]),
    (NoScheduler, NO_SERVER),
)


class DirectTransport:
    """``Members`` and ``Mail`` on the store, for a deployment with no HTTP server
    (MBR-19)."""

    def __init__(
        self,
        environ: Mapping[str, str],
        members_of: MembersOf | None,
        mail_of: MailOf | None = None,
        hub_of: MailOf | None = None,
        *,
        tenant: str,
    ) -> None:
        self._tenant = tenant
        self._hub_of = hub_of
        self._environ = environ
        self._members_of = members_of
        self._mail_of = mail_of

    async def _members(self) -> Any:
        from .hub import Members

        return await self._service(Members, self._members_of)

    async def _mail(self) -> Any:
        from .hub import Mail

        return await self._service(Mail, self._mail_of)

    async def _service(self, kind: type, seam: MembersOf | None) -> Any:
        if seam is not None:
            return await seam()
        from kubed.mcp import load_config

        from .main import build, components

        try:
            loaded = load_config(
                components=components(), argv=[], environ=self._environ
            )
        except ValueError:
            raise Refused("the store's configuration does not load") from None
        return await build(loaded).resolve(kind)

    async def _do(
        self, act: Callable[[Any], Awaitable[Any]], mail: bool = False
    ) -> Any:
        try:
            return await act(await (self._mail() if mail else self._members()))
        except (HotlineError, ValidationError, StoreConflict, StoreUnavailable) as e:
            if isinstance(e, StoreUnavailable):
                raise Refused(STORE_AWAY, 503) from None
            for kind, status in _STATUS:
                if isinstance(e, kind):
                    raise Refused(REFUSED[status], status) from None
            for kind, text in _DIRECT_TEXT:
                if isinstance(e, kind):
                    raise Refused(text) from None
            raise Refused("the store refused the request") from None
        except OSError:
            raise Refused("the store is unreachable") from None

    async def register(self, reg: Registration) -> Joined:
        return await self._do(lambda m: m.register(self._tenant, reg))

    async def heartbeat(self, key: str, token: str, change: Heartbeat) -> None:
        await self._do(lambda m: m.heartbeat(self._tenant, key, token, change))

    async def leave(self, key: str, token: str) -> None:
        await self._do(lambda m: m.leave(self._tenant, key, token))

    async def take(
        self, key: str, token: str, count: int, wait: float
    ) -> list[dict[str, Any]]:
        return await self._do(
            lambda m: m.take(self._tenant, key, token, count=count, wait=wait),
            mail=True,
        )

    async def ack(self, key: str, token: str, ids: list[str]) -> int:
        return await self._do(lambda m: m.ack(self._tenant, key, token, ids), mail=True)

    async def send(
        self, key: str, token: str, to: str, text: str, context_id: str | None
    ) -> dict[str, str]:
        from .domain import SendRequest

        async def act(members: Any) -> dict[str, str]:
            caller = await members.identify(self._tenant, key, token)
            hub = await self._hub()
            request = SendRequest(to=to, message=text, context_id=context_id)
            record = await hub.send(
                self._tenant, caller, request, wait=0, bound=True, member_key=key
            )
            return {"task_id": record.task_id, "state": record.state.value}

        return await self._do(act)

    async def _hub(self) -> Any:
        from .hub import Hub

        return await self._service(Hub, self._hub_of)


def _transport(
    environ: Mapping[str, str],
    factory: ClientFactory | None,
    members_of: MembersOf | None,
    mail_of: MailOf | None = None,
    hub_of: MailOf | None = None,
    tenant: str | None = None,
    timeout: float = TIMEOUT,
) -> Transport:
    url = environ.get("HOTLINE_URL")
    if url:
        try:
            return HttpTransport(
                url,
                environ.get("HOTLINE_TOKEN") or None,
                factory or httpx2.Client,
                tenant,
                timeout,
            )
        except UnicodeEncodeError:
            raise Refused(BAD_HEADER) from None
        except (httpx2.InvalidURL, ValueError):
            raise Refused(UNREACHABLE) from None
    if (
        members_of is not None
        or mail_of is not None
        or hub_of is not None
        or environ.get("STORE_ENGINE") == "redis"
    ):
        return DirectTransport(
            environ, members_of, mail_of, hub_of, tenant=tenant or DEFAULT_TENANT
        )
    raise Refused(NO_TRANSPORT)


def _invalid(error: ValidationError) -> Usage:
    """Each error's field and message, never its input."""
    parts = []
    for found in error.errors(include_input=False, include_url=False):
        where = ".".join(str(p) for p in found["loc"])
        parts.append(f"{where}: {found['msg']}" if where else found["msg"])
    return Usage("; ".join(parts) or "the arguments are not valid")


def _tenant(named: str | None, source: str) -> str | None:
    """The tenant a command acts in: the slug ``named`` (``--tenant`` or the
    environment's), None when blank. A bad one is a usage error naming ``source``,
    never quoting the value."""
    if named is None or not named.strip():
        return None
    try:
        return tenant_slug(named.strip())
    except InvalidRequest:
        raise Usage(slug_refusal(source)) from None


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


def _append_env(fd: int, joined: Joined, tenant: str | None) -> None:
    """Appends the member's lines through ``fd``, which this closes: the tenant's
    too when the join named one, so the next command acts in it."""
    named = f"{TENANT_VAR}={tenant}\n" if tenant else ""
    text = (
        f"HOTLINE_MEMBER={joined.address}\n{named}{KEY_VAR}={joined.member_key}\n"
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


def _print_mail(taken: list[dict[str, Any]]) -> None:
    """One JSON line a message, flushed: it is out before the ack. A write that
    fails is a ``Refused``, so the ack never runs."""
    try:
        for one in taken:
            shown = {
                k: one.get(k) for k in ("id", "from", "task_id", "context_id", "text")
            }
            # A notice's state and inputs (MAIL-22), where it has them.
            shown |= {k: one[k] for k in ("state", "pending_inputs") if k in one}
            print(json.dumps(shown, ensure_ascii=False), flush=True)
    except OSError:  # a closed pipe, a full disk: the mail stays unacked
        raise Refused(UNWRITABLE) from None


def _stdin_text() -> str:
    try:
        return sys.stdin.read()
    except (OSError, UnicodeDecodeError):
        raise Refused(UNREAD) from None


async def _execute(
    args: argparse.Namespace,
    environ: Mapping[str, str],
    cwd: Path,
    transport: Transport,
    tenant: str | None,
) -> None:
    if args.command == "join":
        try:
            reg = Registration(
                namespace=args.namespace or workspace_namespace(cwd, environ),
                name=args.name,
                harness=args.harness,
                labels=dict(args.label),
                accepts=",".join(a for a in args.accepts if a.strip()) or None,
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
        if tenant and fd is None:
            print(f"{TENANT_VAR}={tenant}")
        if fd is not None:
            _append_env(fd, joined, tenant)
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
    elif args.command == "leave":
        await transport.leave(key, token)
    elif args.command == "take":
        taken = await transport.take(key, token, args.count, args.wait)
        _print_mail(taken)
        # MBR-4: acknowledged only once the messages are out of this process.
        if taken:
            await transport.ack(key, token, [str(one["id"]) for one in taken])
    elif args.command == "send":
        text = _stdin_text() if args.text == "-" else args.text
        if not text.strip():
            raise Usage(NO_TEXT)
        sent = await transport.send(key, token, args.to, text, args.context_id)
        try:
            print(json.dumps(sent), flush=True)
        except OSError:
            raise Refused(UNWRITABLE) from None
    else:
        await transport.ack(key, token, args.ids)


def run(
    argv: Sequence[str],
    environ: Mapping[str, str],
    cwd: Path | None = None,
    *,
    client_factory: ClientFactory | None = None,
    members_of: MembersOf | None = None,
    mail_of: MailOf | None = None,
    hub_of: MailOf | None = None,
) -> int:
    """The ``member`` subcommands, ``argv`` parsed as kubed-mcp's ``Cli`` parses it.
    ``client_factory``, ``members_of``, ``mail_of`` and ``hub_of`` are the seams tests
    use for the two transports; nothing else reads them."""
    try:
        args = _parser().parse_args(list(argv))
    except SystemExit as stop:  # ``--help``, or a usage error
        return int(stop.code or 0)
    return execute(
        args,
        environ,
        cwd,
        client_factory=client_factory,
        members_of=members_of,
        mail_of=mail_of,
        hub_of=hub_of,
    )


def execute(
    args: argparse.Namespace,
    environ: Mapping[str, str],
    cwd: Path | None = None,
    *,
    client_factory: ClientFactory | None = None,
    members_of: MembersOf | None = None,
    mail_of: MailOf | None = None,
    hub_of: MailOf | None = None,
) -> int:
    """The subcommand ``args`` names, parsed by ``arguments``' parser: the exit code."""
    try:
        if args.command != "join":
            _credentials(environ)
        # ``--tenant`` beats the environment, and only a join has the flag.
        tenant = _tenant(getattr(args, "tenant", None), "--tenant") or _tenant(
            environ.get(TENANT_VAR), TENANT_VAR
        )
        transport = _transport(
            environ, client_factory, members_of, mail_of, hub_of, tenant
        )
        try:
            asyncio.run(_execute(args, environ, cwd or Path.cwd(), transport, tenant))
        finally:
            if isinstance(transport, HttpTransport):
                transport.close()
    except Usage as error:
        print(error, file=sys.stderr)
        return 2
    except Refused as error:
        print(f"hotline member: {error}", file=sys.stderr)
        return 1
    return 0
