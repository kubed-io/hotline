"""``hotline member``: join, heartbeat and leave, over HTTP or straight at the store
(MBR-15, MBR-17, MBR-19, MBR-21).

A test never serves. HTTP mode talks to the ASGI app through a synchronous adapter
over ``httpx2.ASGITransport``; direct mode is the store seam (``members_of``) over
the memory engine, plus the real Redis leg when ``HOTLINE_TEST_REDIS_HOST`` is set.
"""

from __future__ import annotations

import asyncio
import os
import stat
import threading
from collections.abc import Callable, Coroutine, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest

from kubed.hotline import member_cli
from kubed.hotline.domain import SendRequest
from kubed.hotline.hub import Hub, Mail, Members
from kubed.hotline.main import cli, create_app
from kubed.hotline.member_cli import run

pytestmark = pytest.mark.unit

ENDS = 10.0
OFF = "the member's token is not current: its name may have been taken over"


class Loop:
    """One event loop on a thread of its own. The memory store is one per event loop,
    so every call a test makes, through HTTP or the store seam, runs on this one."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._thread.start()

    def call(self, coro: Coroutine[Any, Any, Any]) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(ENDS)

    def close(self) -> None:
        async def cancel() -> None:
            others = asyncio.all_tasks() - {asyncio.current_task()}
            for task in others:
                task.cancel()
            await asyncio.gather(*others, return_exceptions=True)

        self.call(cancel())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(ENDS)
        self.loop.close()


class SyncASGI(httpx2.BaseTransport):
    """A synchronous client's way into an ASGI app, on ``loop``."""

    def __init__(self, app: Any, loop: Loop) -> None:
        self._transport = httpx2.ASGITransport(app=app)
        self._loop = loop

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        body = request.read()

        async def call() -> httpx2.Response:
            sent = httpx2.Request(
                request.method, request.url, headers=request.headers, content=body
            )
            got = await self._transport.handle_async_request(sent)
            return httpx2.Response(
                got.status_code, headers=got.headers, content=await got.aread()
            )

        return self._loop.call(call())


class OnLoop:
    """``Members`` as the CLI's own loop sees it: each call hops to ``loop``."""

    def __init__(self, members: Members, loop: Loop) -> None:
        self._members = members
        self._loop = loop

    def __getattr__(self, name: str) -> Callable[..., Any]:
        method = getattr(self._members, name)

        async def call(*args: Any, **kwargs: Any) -> Any:
            return await asyncio.wrap_future(
                asyncio.run_coroutine_threadsafe(
                    method(*args, **kwargs), self._loop.loop
                )
            )  # bounded by the caller's own run

        return call


@dataclass
class Setup:
    app: Any
    mode: str
    loop: Loop

    def __post_init__(self) -> None:
        self.asgi = self.app.server.http_app()

    def client(self, **kwargs: Any) -> httpx2.Client:
        return httpx2.Client(transport=SyncASGI(self.asgi, self.loop), **kwargs)

    def env(self, **extra: str) -> dict[str, str]:
        return ({"HOTLINE_URL": "http://test"} if self.mode == "http" else {}) | extra

    def cli(self, argv: list[str], env: dict[str, str], cwd: Path | None = None) -> int:
        if self.mode == "http":
            return run(argv, env, cwd, client_factory=lambda **kw: self.client(**kw))

        async def members() -> OnLoop:
            return OnLoop(await self.app.resolve(Members), self.loop)

        async def mail() -> OnLoop:
            return OnLoop(await self.app.resolve(Mail), self.loop)

        return run(argv, env, cwd, members_of=members, mail_of=mail)

    def agent(self, name: str) -> dict[str, Any] | None:
        with self.client(base_url="http://test") as web:
            listed = web.get("/agents", params={"status": "all"}).json()["agents"]
        return next((a for a in listed if a["name"].endswith(name)), None)


@pytest.fixture
def loop() -> Iterator[Loop]:
    one = Loop()
    yield one
    one.close()


@pytest.fixture(params=["http", "store"])
def setup(request: pytest.FixtureRequest, app: Any, loop: Loop) -> Setup:
    return Setup(app, request.param, loop)


def lines(out: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in out.splitlines())


def join(setup: Setup, capsys: Any, *extra: str, name: str = "code-245") -> dict:
    argv = ["join", "--namespace", "selenium-flow", "--name", name, *extra]
    assert setup.cli(argv, setup.env()) == 0
    return lines(capsys.readouterr().out)


def test_join_prints_the_member_and_the_credentials(setup: Setup, capsys) -> None:
    code = setup.cli(
        [
            "join",
            "--namespace",
            "selenium-flow",
            "--name",
            "code-245",
            "--label",
            "role=code",
            "--label",
            "number=245",
        ],
        setup.env(),
    )
    assert code == 0
    out = capsys.readouterr().out
    assert [line.split("=")[0] for line in out.splitlines()] == [
        "HOTLINE_MEMBER",
        "HOTLINE_MEMBER_KEY",
        "HOTLINE_MEMBER_TOKEN",
    ]
    got = lines(out)
    assert got["HOTLINE_MEMBER"] == "selenium-flow/code-245"
    assert got["HOTLINE_MEMBER_KEY"].startswith("mbr_")
    assert got["HOTLINE_MEMBER_TOKEN"].startswith("mtk_")
    card = setup.agent("code-245")
    assert card is not None and card["status"] != "offline"
    assert card["labels"] == {"role": "code", "number": "245"}


def test_join_with_an_env_file_prints_only_the_member(
    setup: Setup, tmp_path: Path, capsys
) -> None:
    path = tmp_path / "job.env"
    path.write_text("A=1\n")
    argv = ["join", "--namespace", "ns", "--name", "code-245", "--env-file", str(path)]
    assert setup.cli(argv, setup.env()) == 0
    captured = capsys.readouterr()
    assert captured.out == "HOTLINE_MEMBER=ns/code-245\n"
    written = path.read_text().splitlines()
    assert written[0] == "A=1"
    assert [line.split("=")[0] for line in written[1:]] == [
        "HOTLINE_MEMBER",
        "HOTLINE_MEMBER_KEY",
        "HOTLINE_MEMBER_TOKEN",
    ]
    token = lines("\n".join(written[1:]))["HOTLINE_MEMBER_TOKEN"]
    assert token not in captured.out + captured.err


def test_a_new_env_file_is_0600_and_a_missing_newline_is_kept_apart(
    setup: Setup, tmp_path: Path
) -> None:
    fresh = tmp_path / "fresh.env"
    old = tmp_path / "old.env"
    old.write_text("A=1")
    for path in (fresh, old):
        argv = ["join", "--namespace", "ns", "--name", "n", "--env-file", str(path)]
        assert setup.cli(argv, setup.env()) == 0
    assert stat.S_IMODE(fresh.stat().st_mode) == 0o600
    assert old.read_text().splitlines()[0] == "A=1"


def test_a_re_join_takes_over_the_name(setup: Setup, capsys) -> None:
    first = join(setup, capsys)
    second = join(setup, capsys)
    assert second["HOTLINE_MEMBER_KEY"] == first["HOTLINE_MEMBER_KEY"]
    old = {
        "HOTLINE_MEMBER_KEY": first["HOTLINE_MEMBER_KEY"],
        "HOTLINE_MEMBER_TOKEN": first["HOTLINE_MEMBER_TOKEN"],
    }
    assert setup.cli(["heartbeat"], setup.env(**old)) == 1
    assert OFF in capsys.readouterr().err
    new = {k: v for k, v in second.items() if k != "HOTLINE_MEMBER"}
    assert setup.cli(["heartbeat"], setup.env(**new)) == 0


def test_heartbeat_and_leave_read_the_environment(setup: Setup, capsys) -> None:
    got = join(setup, capsys)
    mine = setup.env(
        HOTLINE_MEMBER_KEY=got["HOTLINE_MEMBER_KEY"],
        HOTLINE_MEMBER_TOKEN=got["HOTLINE_MEMBER_TOKEN"],
    )
    assert setup.cli(["heartbeat", "--title", "T", "--status", "busy"], mine) == 0
    card = setup.agent("code-245")
    assert card is not None and card["status"] == "busy"
    assert "T" in str(card)
    assert setup.cli(["leave"], mine) == 0
    card = setup.agent("code-245")
    assert card is not None and card["status"] == "offline"
    assert setup.cli(["leave"], mine) == 0


@pytest.mark.parametrize("command", ["heartbeat", "leave"])
def test_without_the_variables_exit_2_naming_them(
    setup: Setup, command: str, capsys
) -> None:
    assert setup.cli([command], setup.env(HOTLINE_MEMBER_KEY="mbr_x")) == 2
    err = capsys.readouterr().err
    assert "HOTLINE_MEMBER_KEY" in err and "HOTLINE_MEMBER_TOKEN" in err
    assert "mbr_x" not in err


def test_the_namespace_defaults_to_the_workspace(
    setup: Setup, tmp_path: Path, capsys
) -> None:
    assert setup.cli(["join", "--name", "a"], setup.env(HOTLINE_NAMESPACE="ops")) == 0
    assert lines(capsys.readouterr().out)["HOTLINE_MEMBER"] == "ops/a"
    where = tmp_path / "My Repo"
    assert setup.cli(["join", "--name", "b"], setup.env(), cwd=where) == 0
    assert lines(capsys.readouterr().out)["HOTLINE_MEMBER"] == "my-repo/b"


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["join", "--namespace", "ns"],
        ["join", "--name", "a", "--label", "novalue"],
        ["join", "--name", "a", "--nope", "mtk_secret"],
        ["heartbeat", "--status", "offline"],
        ["wave"],
        ["join", "--name", "Bad Name"],
    ],
)
def test_usage_errors_exit_2(setup: Setup, argv: list[str], capsys) -> None:
    env = setup.env(HOTLINE_MEMBER_KEY="mbr_k", HOTLINE_MEMBER_TOKEN="mtk_secret")
    assert setup.cli(argv, env) == 2
    err = capsys.readouterr().err
    assert err.strip()
    assert "mtk_secret" not in err and "mbr_k" not in err


def test_no_transport_exits_1_naming_both_settings(capsys) -> None:
    for env in ({}, {"STORE_ENGINE": "memory"}):
        assert run(["join", "--namespace", "n", "--name", "a"], env) == 1
        err = capsys.readouterr().err
        assert "HOTLINE_URL" in err and "STORE_ENGINE" in err


def test_an_unreachable_server_exits_1_without_the_url(capsys) -> None:
    env = {"HOTLINE_URL": "http://user:pw@127.0.0.1:1/"}
    assert run(["join", "--namespace", "n", "--name", "a"], env) == 1
    captured = capsys.readouterr()
    shown = captured.out + captured.err
    assert "unreachable" in shown
    assert "user" not in shown and "pw" not in shown and "127.0.0.1" not in shown


def test_hotline_token_is_sent_as_a_bearer(capsys, loop: Loop) -> None:
    seen: list[dict[str, str]] = []

    async def app(scope: Any, receive: Callable, send: Callable) -> None:
        seen.append({k.decode(): v.decode() for k, v in scope["headers"]})
        await receive()
        body = b'{"member_key":"mbr_k","member_token":"mtk_t","address":"n/a"}'
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": body})

    env = {"HOTLINE_URL": "http://test", "HOTLINE_TOKEN": "gw-token"}
    factory = lambda **kw: httpx2.Client(transport=SyncASGI(app, loop), **kw)  # noqa: E731
    argv = ["join", "--namespace", "n", "--name", "a"]
    assert run(argv, env, client_factory=factory) == 0
    assert seen[0]["authorization"] == "Bearer gw-token"
    assert "hotline-member-token" not in seen[0]
    capsys.readouterr()


def test_a_refusal_reads_the_same_on_every_status(capsys, loop: Loop) -> None:
    def answer(status: int) -> int:
        async def app(scope: Any, receive: Callable, send: Callable) -> None:
            await receive()
            await send({"type": "http.response.start", "status": status, "headers": []})
            await send({"type": "http.response.body", "body": b"mtk_leak"})

        env = {
            "HOTLINE_URL": "http://test",
            "HOTLINE_MEMBER_KEY": "mbr_k",
            "HOTLINE_MEMBER_TOKEN": "mtk_t",
        }
        factory = lambda **kw: httpx2.Client(transport=SyncASGI(app, loop), **kw)  # noqa: E731
        return run(["heartbeat"], env, client_factory=factory)

    for status in (400, 403, 404, 409, 503, 500, 302):
        assert answer(status) == 1, status
        err = capsys.readouterr().err
        assert err.strip() and "mtk_" not in err, status


@pytest.mark.skipif(
    not os.environ.get("HOTLINE_TEST_REDIS_HOST"), reason="no Redis to hand"
)
def test_direct_mode_over_redis(capsys) -> None:
    prefix = f"hotline-test-{uuid4().hex}"
    env = {
        "STORE_ENGINE": "redis",
        "REDIS_HOST": os.environ["HOTLINE_TEST_REDIS_HOST"],
        "REDIS_PORT": os.environ.get("HOTLINE_TEST_REDIS_PORT") or "6379",
        "STORE_PREFIX": prefix,
    }
    argv = ["join", "--namespace", "ns", "--name", "a", "--label", "role=code"]
    assert run(argv, env) == 0
    got = lines(capsys.readouterr().out)
    mine = env | {
        "HOTLINE_MEMBER_KEY": got["HOTLINE_MEMBER_KEY"],
        "HOTLINE_MEMBER_TOKEN": got["HOTLINE_MEMBER_TOKEN"],
    }
    app = create_app(
        {
            "store": {"engine": "redis", "prefix": prefix},
            "redis": {"host": env["REDIS_HOST"], "port": int(env["REDIS_PORT"])},
        }
    )
    members = asyncio.run(app.resolve(Members))
    found = asyncio.run(members.find("ns", "a"))
    assert found is not None
    assert found.record.member_key == got["HOTLINE_MEMBER_KEY"]
    assert found.record.labels == {"role": "code"}
    assert found.record.namespace == "ns"
    assert run(["heartbeat"], mine) == 0
    assert run(["leave"], mine) == 0


def test_a_configured_agents_name_is_refused_in_both_modes(
    setup: Setup, capsys
) -> None:
    argv = ["join", "--namespace", "default", "--name", "assistant"]
    assert setup.cli(argv, setup.env()) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == (
        "hotline member: the name is held by a configured agent, "
        "or the member id is bound elsewhere"
    )


@pytest.mark.skipif(
    not os.environ.get("HOTLINE_TEST_REDIS_HOST"), reason="no Redis to hand"
)
def test_direct_mode_with_the_servers_config_file_refuses_a_configured_name(
    tmp_path: Path, capsys
) -> None:
    config = tmp_path / "hotline.yaml"
    config.write_text(
        "backends:\n"
        "- name: main\n"
        "  kind: openai_responses\n"
        "  url: https://example.com/v1\n"
        "agents:\n"
        "- name: assistant\n"
        "  description: A general assistant.\n"
        "  backend: main\n"
    )
    env = {
        "CONFIG_FILE": str(config),
        "STORE_ENGINE": "redis",
        "REDIS_HOST": os.environ["HOTLINE_TEST_REDIS_HOST"],
        "REDIS_PORT": os.environ.get("HOTLINE_TEST_REDIS_PORT") or "6379",
        "STORE_PREFIX": f"hotline-test-{uuid4().hex}",
    }
    argv = ["join", "--namespace", "default", "--name", "assistant"]
    assert run(argv, env) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "held by a configured agent" in captured.err
    assert run(["join", "--namespace", "default", "--name", "other"], env) == 0


@pytest.mark.parametrize("var", ["HOTLINE_MEMBER_TOKEN", "HOTLINE_TOKEN"])
def test_a_non_ascii_token_is_a_fixed_refusal(setup: Setup, var: str, capsys) -> None:
    if setup.mode != "http":
        pytest.skip("a header exists only over HTTP")
    secret = "mtk_sekret\u00c9"
    env = setup.env(HOTLINE_MEMBER_KEY="mbr_" + "0" * 32, **{var: secret})
    env.setdefault("HOTLINE_MEMBER_TOKEN", "mtk_ok")
    assert setup.cli(["heartbeat"], env) == 1
    captured = capsys.readouterr()
    shown = captured.out + captured.err
    assert "not a valid header value" in shown
    assert "sekret" not in shown and "Traceback" not in shown


def test_the_dispatcher_sends_member_here_and_the_rest_to_the_server(capsys) -> None:
    assert cli(["member", "wave"], {}) == 2
    assert "hotline member" in capsys.readouterr().err
    assert cli(["schema"], {}) == 0


def test_direct_mode_loads_the_config_from_the_environment(capsys) -> None:
    """With nothing listening, the store is refused, not a traceback, and the host
    the environment named is not echoed."""
    env = {"STORE_ENGINE": "redis", "REDIS_HOST": "127.0.0.1", "REDIS_PORT": "1"}
    assert run(["join", "--namespace", "n", "--name", "a"], env) == 1
    err = capsys.readouterr().err
    assert err.startswith("hotline member: ") and "Traceback" not in err
    assert "127.0.0.1" not in err


def test_a_bad_env_file_fails_before_any_register_call(
    setup: Setup, tmp_path: Path, capsys
) -> None:
    calls: list[str] = []

    class Counting(SyncASGI):
        def handle_request(self, request: httpx2.Request) -> httpx2.Response:
            calls.append(request.url.path)
            return super().handle_request(request)

    def factory(**kw: Any) -> httpx2.Client:
        return httpx2.Client(transport=Counting(setup.asgi, setup.loop), **kw)

    bad = tmp_path / "missing-dir" / "job.env"
    argv = ["join", "--namespace", "ns", "--name", "a", "--env-file", str(bad)]
    env = {"HOTLINE_URL": "http://test"}
    assert run(argv, env, client_factory=factory) == 1
    captured = capsys.readouterr()
    assert "HOTLINE_MEMBER=" not in captured.out
    assert calls == []
    assert setup.agent("a") is None


def test_an_existing_env_file_ends_up_0600(setup: Setup, tmp_path: Path) -> None:
    path = tmp_path / "job.env"
    path.write_text("A=1\n")
    path.chmod(0o644)
    argv = ["join", "--namespace", "ns", "--name", "a", "--env-file", str(path)]
    assert setup.cli(argv, setup.env()) == 0
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "HOTLINE_MEMBER_TOKEN=" in path.read_text()


def test_a_symlinked_env_file_is_refused(setup: Setup, tmp_path: Path, capsys) -> None:
    target = tmp_path / "target.env"
    target.write_text("A=1\n")
    target.chmod(0o644)
    link = tmp_path / "link.env"
    link.symlink_to(target)
    dangling = tmp_path / "dangling.env"
    dangling.symlink_to(tmp_path / "created.env")
    for path in (link, dangling):
        argv = ["join", "--namespace", "ns", "--name", "a", "--env-file", str(path)]
        assert setup.cli(argv, setup.env()) == 1
        captured = capsys.readouterr()
        assert "HOTLINE_MEMBER=" not in captured.out
    assert target.read_text() == "A=1\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert not (tmp_path / "created.env").exists()
    assert setup.agent("a") is None


@pytest.mark.parametrize("url", ["http://u:secret@host:abc", "http://u:secret@[::1"])
def test_a_malformed_url_is_unreachable_without_a_traceback(url: str, capsys) -> None:
    assert run(["join", "--namespace", "n", "--name", "a"], {"HOTLINE_URL": url}) == 1
    err = capsys.readouterr().err
    assert "unreachable" in err and "Traceback" not in err
    assert "secret" not in err and "abc" not in err


def test_an_abbreviated_flag_does_not_echo_its_value(capsys) -> None:
    env = {"HOTLINE_URL": "http://test"}
    assert run(["join", "--na=mtk_SECRETX"], env) == 2
    assert "mtk_SECRETX" not in capsys.readouterr().err


# --- take, ack and reply (MBR-4, MBR-15) -----------------------------------------


@pytest.fixture
def docket() -> Any:
    from tests.fakes import FakeDocket

    return FakeDocket()


def mine(got: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in got.items() if k.startswith("HOTLINE_MEMBER_")}


def send(setup: Setup, docket: Any, to: str, text: str) -> str:
    from kubed.mcp.tasks import Docket

    async def go() -> str:
        setup.app.override(Docket, docket)
        hub = await setup.app.resolve(Hub)
        record = await hub.send("alice", SendRequest(to=to, message=text), wait=0)
        return record.task_id

    return setup.loop.call(go())


def test_take_prints_one_json_line_then_acks(setup: Setup, docket, capsys) -> None:
    import json

    got = join(setup, capsys, name="box-a")
    env = setup.env(**mine(got))
    task_id = send(setup, docket, "selenium-flow/box-a", "hello")
    send(setup, docket, "selenium-flow/box-a", "again")
    assert setup.cli(["take"], env) == 0
    out = capsys.readouterr().out
    rows = [json.loads(line) for line in out.splitlines()]
    assert len(rows) == 2
    assert set(rows[0]) == {"id", "from", "task_id", "context_id", "text"}
    assert rows[0]["task_id"] == task_id and rows[0]["text"] == "hello"
    # Acked after printing: a rerun, even past the retake idle, has nothing.
    assert setup.cli(["take", "--count", "5", "--wait", "0"], env) == 0
    assert capsys.readouterr().out == ""


def test_take_with_no_mail_prints_nothing(setup: Setup, capsys) -> None:
    got = join(setup, capsys, name="box-b")
    assert setup.cli(["take"], setup.env(**mine(got))) == 0
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def test_take_acks_only_after_printing(capsys) -> None:
    seen: list[str] = []

    class Spy:
        async def take(self, key, token, count, wait):
            return [
                {
                    "id": "1-0",
                    "from": "a",
                    "task_id": "t",
                    "context_id": "c",
                    "text": "x",
                }
            ]

        async def ack(self, key, token, ids):
            seen.append(capsys.readouterr().out)

    args = member_cli._parser().parse_args(["take"])
    env = {"HOTLINE_MEMBER_KEY": "k", "HOTLINE_MEMBER_TOKEN": "t"}
    asyncio.run(member_cli._execute(args, env, Path(), Spy()))
    assert len(seen) == 1 and seen[0].count("\n") == 1


def test_ack_takes_an_id_and_refuses_a_malformed_one(
    setup: Setup, docket, capsys
) -> None:
    got = join(setup, capsys, name="box-d")
    env = setup.env(**mine(got))
    send(setup, docket, "selenium-flow/box-d", "one")
    assert setup.cli(["ack", "0-0"], env) == 0
    assert setup.cli(["ack", "not an id"], env) == 1
    assert "invalid" in capsys.readouterr().err


def test_reply_completes_the_task(setup: Setup, docket, capsys) -> None:
    got = join(setup, capsys, name="box-e")
    env = setup.env(**mine(got))
    task_id = send(setup, docket, "selenium-flow/box-e", "q")
    assert setup.cli(["reply", task_id, "the answer"], env) == 0
    assert capsys.readouterr().out == ""
    assert setup.cli(["reply", task_id, "again"], env) == 1
    assert "hotline member: " in capsys.readouterr().err


def test_reply_dash_reads_stdin(setup: Setup, docket, capsys, monkeypatch) -> None:
    import io

    got = join(setup, capsys, name="box-f")
    env = setup.env(**mine(got))
    task_id = send(setup, docket, "selenium-flow/box-f", "q")
    monkeypatch.setattr("sys.stdin", io.StringIO("from stdin\n"))
    assert setup.cli(["reply", task_id, "-"], env) == 0

    async def text() -> str:
        from kubed.hotline.hub import Hub

        hub = await setup.app.resolve(Hub)
        return (await hub.get("alice", task_id)).model_dump_json()

    assert "from stdin" in setup.loop.call(text())


def test_take_refusals_are_the_fixed_texts(setup: Setup, capsys) -> None:
    got = join(setup, capsys, name="box-g")
    wrong = setup.env(**mine(got) | {"HOTLINE_MEMBER_TOKEN": "mtk_wrong"})
    assert setup.cli(["take"], wrong) == 1
    assert capsys.readouterr().err == f"hotline member: {OFF}\n"
    gone = setup.env(**mine(got) | {"HOTLINE_MEMBER_KEY": "mbr_nope"})
    assert setup.cli(["take"], gone) == 1
    assert "no such member" in capsys.readouterr().err
    assert setup.cli(["take"], setup.env()) == 2


@pytest.mark.parametrize(
    "argv",
    [
        ["take", "--count", "0"],
        ["take", "--wait", "-1"],
        ["take", "--count", "x"],
        ["ack"],
        ["reply", "t"],
    ],
)
def test_take_ack_reply_usage_errors_exit_2(setup: Setup, argv, capsys) -> None:
    got = join(setup, capsys, name="box-h")
    assert setup.cli(argv, setup.env(**mine(got))) == 2


@pytest.mark.skipif(
    not os.environ.get("HOTLINE_TEST_REDIS_HOST"), reason="no Redis to hand"
)
def test_take_ack_and_reply_in_direct_mode_over_redis(capsys) -> None:
    import json

    from kubed.mcp.tasks import Docket

    from tests.fakes import FakeDocket

    prefix = f"hotline-test-{uuid4().hex}"
    host = os.environ["HOTLINE_TEST_REDIS_HOST"]
    port = os.environ.get("HOTLINE_TEST_REDIS_PORT") or "6379"
    env = {
        "STORE_ENGINE": "redis",
        "REDIS_HOST": host,
        "REDIS_PORT": port,
        "STORE_PREFIX": prefix,
    }
    assert run(["join", "--namespace", "ns", "--name", "a"], env) == 0
    mine_ = env | mine(lines(capsys.readouterr().out))
    app = create_app(
        {
            "store": {"engine": "redis", "prefix": prefix},
            "redis": {"host": host, "port": int(port)},
        }
    )
    app.override(Docket, FakeDocket())

    async def send_two() -> list[str]:
        hub = await app.resolve(Hub)
        return [
            (await hub.send("alice", SendRequest(to="ns/a", message=t), wait=0)).task_id
            for t in ("one", "two")
        ]

    first, second = asyncio.run(send_two())
    assert run(["take"], mine_) == 0
    rows = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert [r["text"] for r in rows] == ["one", "two"]
    assert run(["take"], mine_) == 0
    assert capsys.readouterr().out == ""
    assert run(["reply", first, "done"], mine_) == 0
    assert run(["reply", second, "done too"], mine_) == 0
    assert run(["ack", rows[0]["id"]], mine_) == 0


NO_TASK = "no such task in this member's mail"
ENDED = "the task has already ended"


def test_reply_refusals_name_the_task_not_the_member(
    setup: Setup, docket, capsys
) -> None:
    got = join(setup, capsys, name="box-i")
    env = setup.env(**mine(got))
    task_id = send(setup, docket, "selenium-flow/box-i", "q")
    assert setup.cli(["reply", "tsk_" + "0" * 32, "x"], env) == 1
    assert capsys.readouterr().err == f"hotline member: {NO_TASK}\n"
    assert setup.cli(["reply", task_id, "done"], env) == 0
    assert setup.cli(["reply", task_id, "again"], env) == 1
    assert capsys.readouterr().err == f"hotline member: {ENDED}\n"


def test_take_and_ack_404_still_name_the_member(setup: Setup, capsys) -> None:
    got = join(setup, capsys, name="box-j")
    gone = setup.env(**mine(got) | {"HOTLINE_MEMBER_KEY": "mbr_nope"})
    for argv in (["take"], ["ack", "0-0"], ["reply", "tsk_x", "y"]):
        assert setup.cli(argv, gone) == 1
        assert "no such member" in capsys.readouterr().err


def test_a_blank_reply_is_refused_as_invalid(
    setup: Setup, docket, capsys, monkeypatch
) -> None:
    import io

    got = join(setup, capsys, name="box-k")
    env = setup.env(**mine(got))
    task_id = send(setup, docket, "selenium-flow/box-k", "q")
    assert setup.cli(["reply", task_id, " "], env) == 1
    assert "invalid" in capsys.readouterr().err
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert setup.cli(["reply", task_id, "-"], env) == 1
    assert "invalid" in capsys.readouterr().err


def test_take_and_reply_in_direct_mode_say_nothing_without_a_docket(
    setup: Setup, docket, capsys, caplog
) -> None:
    """Outside a server there is no Docket to cancel the expiry on: not an error."""
    if setup.mode == "http":
        pytest.skip("direct mode only")
    got = join(setup, capsys, name="box-l")
    env = setup.env(**mine(got))
    first = send(setup, docket, "selenium-flow/box-l", "one")
    send(setup, docket, "selenium-flow/box-l", "two")

    async def without() -> None:
        mail = await setup.app.resolve(Mail)

        async def gone() -> Any:
            raise LookupError("Docket")

        mail._timers._docket = gone

    setup.loop.call(without())
    capsys.readouterr()
    caplog.clear()
    assert setup.cli(["take"], env) == 0
    assert setup.cli(["reply", first, "done"], env) == 0
    # A warning with no handler of the CLI's own is what reaches stderr.
    assert [r.getMessage() for r in caplog.records if r.levelno >= 30] == []
    assert capsys.readouterr().err == ""


def _answering(status: int, error: str, detail: str):
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json={"error": error, "detail": detail})

    return lambda **kw: httpx2.Client(transport=httpx2.MockTransport(handler), **kw)


def test_a_reply_404_is_told_apart_by_its_error_code(capsys) -> None:
    env = {
        "HOTLINE_URL": "http://test",
        "HOTLINE_MEMBER_KEY": "mbr_k",
        "HOTLINE_MEMBER_TOKEN": "mtk_t",
    }
    argv = ["reply", "tsk_x", "y"]
    # The text is no part of it: only the code is.
    task = _answering(404, "task_not_found", "something else")
    assert run(argv, env, client_factory=task) == 1
    assert capsys.readouterr().err == f"hotline member: {NO_TASK}\n"
    member = _answering(404, "not_found", "no such task")
    assert run(argv, env, client_factory=member) == 1
    assert "no such member" in capsys.readouterr().err


def test_the_cli_imports_neither_fastmcp_nor_docket() -> None:
    import subprocess
    import sys

    code = (
        "import sys; import kubed.hotline.member_cli; "
        "bad = sorted(m for m in sys.modules "
        "if m.split('.')[0] in ('fastmcp', 'docket')); "
        "print(bad); sys.exit(1 if bad else 0)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_broken_pipe_while_printing_is_a_clean_refusal_and_no_ack(
    capsys, monkeypatch
) -> None:
    acked: list[list[str]] = []

    class Spy:
        async def take(self, key, token, count, wait):
            return [
                {
                    "id": "1-0",
                    "from": "a",
                    "task_id": "t",
                    "context_id": "c",
                    "text": "x",
                }
            ]

        async def ack(self, key, token, ids):
            acked.append(ids)

    class Broken:
        def write(self, text: str) -> int:
            raise BrokenPipeError(32, "Broken pipe")

        def flush(self) -> None:
            raise BrokenPipeError(32, "Broken pipe")

    monkeypatch.setattr(member_cli, "_transport", lambda *a, **k: Spy())
    env = {"HOTLINE_MEMBER_KEY": "k", "HOTLINE_MEMBER_TOKEN": "t"}
    monkeypatch.setattr("sys.stdout", Broken())
    assert run(["take"], env) == 1
    err = capsys.readouterr().err
    assert err == "hotline member: the mail could not be written to the output\n"
    assert acked == []
