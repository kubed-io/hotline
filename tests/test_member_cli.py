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
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest

from kubed.hotline import member_cli
from kubed.hotline.domain import DEFAULT_TENANT, SendRequest
from kubed.hotline.domain.selection import SHAPE
from kubed.hotline.hub import Hub, Mail, Members
from kubed.hotline.main import cli, create_app
from kubed.hotline.member_cli import run
from tests.member_seams import Loop, OnLoop, Setup, SyncASGI

pytestmark = pytest.mark.unit

OFF = "the member's token is not current: its name may have been taken over"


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


def test_join_sends_accepts(setup: Setup, capsys) -> None:
    join(
        setup,
        capsys,
        "--accepts",
        "*/cluster-*",
        "--accepts",
        " ",
        "--accepts",
        "label:team=party",
    )
    held = setup.record("selenium-flow", "code-245")
    assert held is not None and held.accepts == "*/cluster-*,label:team=party"
    join(setup, capsys, name="plain")
    plain = setup.record("selenium-flow", "plain")
    assert plain is not None and plain.accepts is None


def test_a_bad_accepts_is_a_usage_error(setup: Setup, capsys) -> None:
    argv = ["join", "--namespace", "ns", "--name", "a", "--accepts", "Bad"]
    assert setup.cli(argv, setup.env()) == 2
    err = capsys.readouterr().err
    assert f"accepts: Value error, accepts item 1 {SHAPE}" in err
    assert setup.record("ns", "a") is None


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
def test_direct_mode_over_redis(capsys, own_prefix) -> None:
    prefix = own_prefix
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
    found = asyncio.run(members.find(DEFAULT_TENANT, "ns", "a"))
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
    tmp_path: Path, capsys, own_prefix: str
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
        "STORE_PREFIX": own_prefix,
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


def test_member_is_a_command_of_its_own_and_the_rest_the_server_s(capsys) -> None:
    """kubed-mcp's ``Cli`` hands ``member``'s tokens to its parser, never to the
    config, and a usage error echoes none of them."""
    assert cli(["member", "wave"], {}) == 2
    err = capsys.readouterr().err
    assert err.startswith("hotline member: ") and "wave" not in err
    assert cli(["member", "join", "--name", "a", "--port", "sekret"], {}) == 2
    err = capsys.readouterr().err
    assert "unrecognized arguments" in err and "sekret" not in err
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


# --- take and ack (MBR-4, MBR-15) -----------------------------------------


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
        record = await hub.send(
            DEFAULT_TENANT, "alice", SendRequest(to=to, message=text), wait=0
        )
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
    asyncio.run(member_cli._execute(args, env, Path(), Spy(), None))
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
    ],
)
def test_take_and_ack_usage_errors_exit_2(setup: Setup, argv, capsys) -> None:
    got = join(setup, capsys, name="box-h")
    assert setup.cli(argv, setup.env(**mine(got))) == 2


@pytest.mark.skipif(
    not os.environ.get("HOTLINE_TEST_REDIS_HOST"), reason="no Redis to hand"
)
def test_take_and_ack_in_direct_mode_over_redis(capsys, own_prefix) -> None:
    import json

    from kubed.mcp.tasks import Docket

    from tests.fakes import FakeDocket

    prefix = own_prefix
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
            (
                await hub.send(
                    DEFAULT_TENANT, "alice", SendRequest(to="ns/a", message=t), wait=0
                )
            ).task_id
            for t in ("one", "two")
        ]

    asyncio.run(send_two())
    assert run(["take"], mine_) == 0
    rows = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert [r["text"] for r in rows] == ["one", "two"]
    assert run(["take"], mine_) == 0
    assert capsys.readouterr().out == ""
    assert run(["ack", rows[0]["id"]], mine_) == 0


def test_take_and_ack_404_still_name_the_member(setup: Setup, capsys) -> None:
    got = join(setup, capsys, name="box-j")
    gone = setup.env(**mine(got) | {"HOTLINE_MEMBER_KEY": "mbr_nope"})
    for argv in (["take"], ["ack", "0-0"]):
        assert setup.cli(argv, gone) == 1
        assert "no such member" in capsys.readouterr().err


def test_take_in_direct_mode_says_nothing_without_a_docket(
    setup: Setup, docket, capsys, caplog
) -> None:
    """Outside a server there is no Docket to cancel the expiry on: not an error."""
    if setup.mode == "http":
        pytest.skip("direct mode only")
    got = join(setup, capsys, name="box-l")
    env = setup.env(**mine(got))
    send(setup, docket, "selenium-flow/box-l", "one")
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
    # A warning with no handler of the CLI's own is what reaches stderr.
    assert [r.getMessage() for r in caplog.records if r.levelno >= 30] == []
    assert capsys.readouterr().err == ""


# --- send (#15, Decided 7) ------------------------------------------------

NO_AGENT = "no such agent"


def joined(setup: Setup, capsys: Any, docket: Any, name: str) -> dict[str, str]:
    """A member's variables, with the fake Docket in place before any hub exists."""
    from kubed.mcp.tasks import Docket

    setup.app.override(Docket, docket)
    return setup.env(**mine(join(setup, capsys, name=name)))


def one_line(capsys: Any) -> dict[str, str]:
    import json

    [line] = capsys.readouterr().out.splitlines()
    return json.loads(line)


def test_send_prints_one_json_line_for_a_new_task(setup: Setup, docket, capsys) -> None:
    a = joined(setup, capsys, docket, "box-a")
    join(setup, capsys, name="box-b")
    assert setup.cli(["send", "selenium-flow/box-b", "hello there"], a) == 0
    got = one_line(capsys)
    assert set(got) == {"task_id", "state"} and got["state"] == "submitted"


def test_send_reads_stdin_for_a_dash(
    setup: Setup, docket, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io

    a = joined(setup, capsys, docket, "box-a")
    b = setup.env(**mine(join(setup, capsys, name="box-b")))
    monkeypatch.setattr("sys.stdin", io.StringIO("from stdin\nline two"))
    assert setup.cli(["send", "selenium-flow/box-b", "-"], a) == 0
    capsys.readouterr()
    assert setup.cli(["take"], b) == 0
    text = one_line(capsys)["text"]
    assert text == "from stdin\nline two"


def test_a_member_answers_by_sending_and_the_task_completes(
    setup: Setup, docket, capsys
) -> None:
    a = joined(setup, capsys, docket, "box-a")
    b = setup.env(**mine(join(setup, capsys, name="box-b")))
    assert setup.cli(["send", "selenium-flow/box-b", "question"], a) == 0
    opened = one_line(capsys)
    assert setup.cli(["take"], b) == 0
    capsys.readouterr()
    assert setup.cli(["send", "selenium-flow/box-a", "answer"], b) == 0
    assert one_line(capsys) == {"task_id": opened["task_id"], "state": "completed"}


def test_send_refusals_are_the_fixed_texts(setup: Setup, docket, capsys) -> None:
    a = joined(setup, capsys, docket, "box-a")
    secret = "selenium-flow/nobody-secret"
    assert setup.cli(["send", secret, "hi"], a) == 1
    err = capsys.readouterr().err
    assert "no such agent" in err and "secret" not in err
    wrong = a | {"HOTLINE_MEMBER_TOKEN": "mtk_wrong"}
    assert setup.cli(["send", "selenium-flow/box-a", "hi"], wrong) == 1
    assert capsys.readouterr().err == f"hotline member: {OFF}\n"
    gone = a | {"HOTLINE_MEMBER_KEY": "mbr_nope"}
    assert setup.cli(["send", "selenium-flow/box-a", "hi"], gone) == 1
    assert "no such member" in capsys.readouterr().err
    assert setup.cli(["send", "selenium-flow/box-a", "hi"], setup.env()) == 2


@pytest.mark.parametrize("text", ["", "  "])
def test_a_blank_send_is_a_usage_error(setup: Setup, docket, capsys, text) -> None:
    a = joined(setup, capsys, docket, "box-a")
    assert setup.cli(["send", "selenium-flow/box-a", text], a) == 2
    assert capsys.readouterr().err == "the message text is blank\n"


def open_context(setup: Setup, sender: str, task_id: str) -> str:
    """The conversation ``sender``'s task ``task_id`` is in."""

    async def go() -> str:
        record = await (await setup.app.resolve(Hub)).get(
            DEFAULT_TENANT, sender, task_id
        )
        return record.context_id

    return setup.loop.call(go())


@pytest.mark.parametrize(
    ("to", "extra", "text"),
    [
        ("selenium-flow/nobody", [], "no such agent"),
        (
            "selenium-flow/box-b",
            ["--context-id", "ctx_nope"],
            "no such conversation with that agent",
        ),
        ("reviewer", [], "the agent is offline"),
    ],
    ids=["unknown_agent", "context_not_found", "agent_offline"],
)
def test_a_refused_send_reads_the_code_s_fixed_text(
    setup: Setup, docket, capsys, to: str, extra: list[str], text: str
) -> None:
    a = joined(setup, capsys, docket, "box-a")
    join(setup, capsys, name="box-b")
    assert setup.cli(["send", to, "hi", *extra], a) == 1
    assert capsys.readouterr().err == f"hotline member: {text}\n"


def test_a_busy_conversation_reads_the_code_s_fixed_text(
    setup: Setup, docket, capsys
) -> None:
    """A configured agent's task stays ``submitted`` under the fake Docket, so the
    conversation it holds is busy for the next send."""
    a = joined(setup, capsys, docket, "box-a")
    assert setup.cli(["send", "assistant", "one"], a) == 0
    first = one_line(capsys)
    context = open_context(setup, "selenium-flow/box-a", first["task_id"])
    assert setup.cli(["send", "assistant", "two", "--context-id", context], a) == 1
    err = capsys.readouterr().err
    assert err == "hotline member: the conversation is busy with an earlier task\n"


# --- A send without a server (#15, I1 direct mode) ------------------------


def tasks_of(setup: Setup, caller: str, agent: str) -> list[Any]:
    from kubed.hotline.domain import TaskQuery

    async def go() -> list[Any]:
        hub = await setup.app.resolve(Hub)
        return (
            await hub.list_tasks(DEFAULT_TENANT, caller, TaskQuery(agent=agent))
        ).tasks

    return setup.loop.call(go())


def test_a_direct_send_to_a_backend_agent_leaves_no_failed_task(
    setup: Setup, capsys
) -> None:
    """Direct mode has no Docket: the send is refused before a task is made."""
    if setup.mode == "http":
        pytest.skip("direct mode only")
    a = setup.env(**mine(join(setup, capsys, name="box-a")))
    capsys.readouterr()
    assert setup.cli(["send", "assistant", "hi"], a) == 1
    assert member_cli.NO_SERVER in capsys.readouterr().err
    assert tasks_of(setup, "selenium-flow/box-a", "assistant") == []


def test_a_direct_follow_up_keeps_the_open_task(setup: Setup, docket, capsys) -> None:
    if setup.mode == "http":
        pytest.skip("direct mode only")
    from kubed.hotline.domain import TaskState

    a = joined(setup, capsys, docket, "box-a")
    join(setup, capsys, name="box-b")
    assert setup.cli(["send", "selenium-flow/box-b", "first"], a) == 0
    opened = one_line(capsys)

    async def without() -> None:
        hub = await setup.app.resolve(Hub)

        async def gone() -> Any:
            raise LookupError("Docket")

        hub._turns._docket = gone
        hub._mail._timers._docket = gone

    setup.loop.call(without())
    assert setup.cli(["send", "selenium-flow/box-b", "second"], a) == 1
    assert member_cli.NO_SERVER in capsys.readouterr().err
    [task] = tasks_of(setup, "selenium-flow/box-a", "selenium-flow/box-b")
    assert task.task_id == opened["task_id"] and task.state == TaskState.SUBMITTED


def test_a_direct_answer_needs_no_server(setup: Setup, docket, capsys) -> None:
    if setup.mode == "http":
        pytest.skip("direct mode only")
    a = joined(setup, capsys, docket, "box-a")
    b = setup.env(**mine(join(setup, capsys, name="box-b")))
    assert setup.cli(["send", "selenium-flow/box-b", "question"], a) == 0
    opened = one_line(capsys)

    async def without() -> None:
        hub = await setup.app.resolve(Hub)

        async def gone() -> Any:
            raise LookupError("Docket")

        hub._turns._docket = gone
        hub._mail._timers._docket = gone

    setup.loop.call(without())
    assert setup.cli(["send", "selenium-flow/box-a", "answer"], b) == 0
    assert one_line(capsys) == {"task_id": opened["task_id"], "state": "completed"}


@pytest.mark.parametrize("argv", [["take"], ["ack", "0-0"], ["heartbeat"]])
def test_a_lookup_error_is_not_reported_as_needing_the_server(
    setup: Setup, capsys, monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    """Only the missing Docket reads as "needs Hotline's server": any other
    ``LookupError`` is a bug, never that text."""
    if setup.mode == "http":
        pytest.skip("direct mode only")
    got = join(setup, capsys, name="box-a")
    env = setup.env(**mine(got))

    async def broken(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise KeyError("a bug in the hub")

    for kind in (Mail, Members):
        for name in ("take", "ack", "heartbeat"):
            monkeypatch.setattr(kind, name, broken, raising=False)
    capsys.readouterr()
    with pytest.raises(KeyError):
        setup.cli(argv, env)
    assert member_cli.NO_SERVER not in capsys.readouterr().err


@pytest.mark.skipif(
    not os.environ.get("HOTLINE_TEST_REDIS_HOST"), reason="no Redis to hand"
)
def test_send_in_direct_mode_over_redis(capsys, own_prefix) -> None:
    host = os.environ["HOTLINE_TEST_REDIS_HOST"]
    port = os.environ.get("HOTLINE_TEST_REDIS_PORT") or "6379"
    env = {
        "STORE_ENGINE": "redis",
        "REDIS_HOST": host,
        "REDIS_PORT": port,
        "STORE_PREFIX": own_prefix,
    }
    assert run(["join", "--namespace", "ns", "--name", "a"], env) == 0
    a = env | mine(lines(capsys.readouterr().out))
    assert run(["join", "--namespace", "ns", "--name", "b"], env) == 0
    b = env | mine(lines(capsys.readouterr().out))
    # A new message arms a timer on Docket, which only a serving server has.
    assert run(["send", "ns/b", "question"], a) == 1
    assert "needs Hotline's server" in capsys.readouterr().err
    app = create_app(
        {
            "store": {"engine": "redis", "prefix": own_prefix},
            "redis": {"host": host, "port": int(port)},
        }
    )
    from kubed.mcp.tasks import Docket

    from tests.fakes import FakeDocket

    app.override(Docket, FakeDocket())

    async def open_task() -> str:
        hub = await app.resolve(Hub)
        record = await hub.send(
            DEFAULT_TENANT, "ns/a", SendRequest(to="ns/b", message="q"), wait=0
        )
        return record.task_id

    opened = asyncio.run(open_task())
    assert run(["take"], b) == 0
    capsys.readouterr()
    assert run(["send", "ns/a", "answer"], b) == 0
    assert one_line(capsys) == {"task_id": opened, "state": "completed"}
    assert run(["send", "ns/nobody", "x"], a) == 1
    assert "no such agent" in capsys.readouterr().err


# --- Tenants (TNT-7, MBR-15, MBR-19) ---


def roster_of(setup: Setup, tenant: str) -> list[str]:
    async def read() -> list[str]:
        members = await setup.app.resolve(Members)
        return [m.record.name for m in await members.roster(tenant)]

    return setup.loop.call(read())


def test_hotline_member_takes_its_tenant_from_the_flag_and_the_environment(
    setup: Setup, capsys
) -> None:
    flag = ["join", "--namespace", "ns", "--tenant", "work"]
    assert setup.cli([*flag, "--name", "a"], setup.env()) == 0
    out = capsys.readouterr().out
    assert [line.split("=")[0] for line in out.splitlines()] == [
        "HOTLINE_MEMBER",
        "HOTLINE_TENANT",
        "HOTLINE_MEMBER_KEY",
        "HOTLINE_MEMBER_TOKEN",
    ]
    assert lines(out)["HOTLINE_TENANT"] == "work"
    envs = ["join", "--namespace", "ns", "--name", "b"]
    assert setup.cli(envs, setup.env(HOTLINE_TENANT="work")) == 0
    capsys.readouterr()
    beats = ["join", "--namespace", "ns", "--name", "c", "--tenant", "personal"]
    assert setup.cli(beats, setup.env(HOTLINE_TENANT="work")) == 0
    assert lines(capsys.readouterr().out)["HOTLINE_TENANT"] == "personal"
    assert sorted(roster_of(setup, "work")) == ["a", "b"]
    assert roster_of(setup, "personal") == ["c"]
    assert roster_of(setup, DEFAULT_TENANT) == []


def test_a_join_without_a_tenant_prints_none_and_joins_default(
    setup: Setup, capsys
) -> None:
    got = join(setup, capsys)
    assert "HOTLINE_TENANT" not in got
    assert roster_of(setup, DEFAULT_TENANT) == ["code-245"]


def test_the_env_file_carries_the_tenant(setup: Setup, tmp_path: Path, capsys) -> None:
    path = tmp_path / "job.env"
    argv = ["join", "--namespace", "ns", "--name", "a", "--tenant", "work"]
    assert setup.cli([*argv, "--env-file", str(path)], setup.env()) == 0
    assert capsys.readouterr().out == "HOTLINE_MEMBER=ns/a\n"
    assert [x.split("=")[0] for x in path.read_text().splitlines()] == [
        "HOTLINE_MEMBER",
        "HOTLINE_TENANT",
        "HOTLINE_MEMBER_KEY",
        "HOTLINE_MEMBER_TOKEN",
    ]


def test_the_other_verbs_act_in_the_environments_tenant(setup: Setup, capsys) -> None:
    flag = ["join", "--namespace", "ns", "--name", "a", "--tenant", "work"]
    assert setup.cli(flag, setup.env()) == 0
    got = lines(capsys.readouterr().out)
    mine = setup.env(
        HOTLINE_MEMBER_KEY=got["HOTLINE_MEMBER_KEY"],
        HOTLINE_MEMBER_TOKEN=got["HOTLINE_MEMBER_TOKEN"],
    )
    # In no tenant, or another, the key is no member's (a 1 and the 404's text).
    for wrong in (mine, {**mine, "HOTLINE_TENANT": "personal"}):
        for argv in (["heartbeat"], ["take"], ["ack", "x"], ["leave"]):
            assert setup.cli(argv, wrong) == 1, argv
            assert "no such member" in capsys.readouterr().err
    right = {**mine, "HOTLINE_TENANT": "work"}
    assert setup.cli(["heartbeat"], right) == 0
    assert setup.cli(["take"], right) == 0
    assert setup.cli(["leave"], right) == 0


@pytest.mark.parametrize(
    "argv,env,named",
    [
        (["join", "--name", "a", "--tenant", "Work"], {}, "--tenant"),
        (["join", "--name", "a"], {"HOTLINE_TENANT": "a:b"}, "HOTLINE_TENANT"),
        (["heartbeat"], {"HOTLINE_TENANT": "Bad Tenant"}, "HOTLINE_TENANT"),
    ],
)
def test_a_bad_tenant_is_exit_2_and_quotes_nothing(
    setup: Setup, argv: list[str], env: dict[str, str], named: str, capsys
) -> None:
    both = setup.env(HOTLINE_MEMBER_KEY="mbr_k", HOTLINE_MEMBER_TOKEN="mtk_t", **env)
    assert setup.cli(argv, both) == 2
    err = capsys.readouterr().err
    assert f"{named} must be a slug" in err
    for secret in ("Work", "a:b", "Bad Tenant"):
        assert secret not in err.replace(f"{named} must be a slug", "")


def test_every_http_verb_sends_the_tenant_header(capsys) -> None:
    seen: list[tuple[str, str | None]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.url.path, request.headers.get("Hotline-Tenant")))
        if request.url.path.endswith("/take"):
            return httpx2.Response(204)
        if request.url.path.endswith("/ack"):
            return httpx2.Response(200, json={"acked": 0})
        if request.url.path.endswith("/send"):
            return httpx2.Response(200, json={"task_id": "t", "state": "submitted"})
        if request.url.path.endswith("/register"):
            return httpx2.Response(
                200,
                json={
                    "member_key": "mbr_k",
                    "member_token": "mtk_t",
                    "address": "ns/a",
                },
            )
        return httpx2.Response(204)

    def factory(**kw: Any) -> httpx2.Client:
        return httpx2.Client(transport=httpx2.MockTransport(handle), **kw)

    base = {"HOTLINE_URL": "http://test", "HOTLINE_MEMBER_KEY": "mbr_k"}
    base["HOTLINE_MEMBER_TOKEN"] = "mtk_t"
    for tenant in ("work", None):
        env = {**base, **({"HOTLINE_TENANT": tenant} if tenant else {})}
        seen.clear()
        for argv in (
            ["join", "--namespace", "ns", "--name", "a"],
            ["heartbeat"],
            ["take"],
            ["ack", "x"],
            ["send", "ns/b", "hi"],
            ["leave"],
        ):
            assert run(argv, env, client_factory=factory) == 0, argv
        assert len(seen) == 6 and {h for _, h in seen} == {tenant}
    capsys.readouterr()


@pytest.mark.skipif(
    not os.environ.get("HOTLINE_TEST_REDIS_HOST"), reason="no Redis to hand"
)
def test_the_real_direct_transport_acts_in_its_tenant(capsys, own_prefix) -> None:
    env = {
        "STORE_ENGINE": "redis",
        "REDIS_HOST": os.environ["HOTLINE_TEST_REDIS_HOST"],
        "REDIS_PORT": os.environ.get("HOTLINE_TEST_REDIS_PORT") or "6379",
        "STORE_PREFIX": own_prefix,
    }
    argv = ["join", "--namespace", "ns", "--name", "a", "--tenant", "work"]
    assert run(argv, env) == 0
    got = lines(capsys.readouterr().out)
    mine = env | {
        "HOTLINE_MEMBER_KEY": got["HOTLINE_MEMBER_KEY"],
        "HOTLINE_MEMBER_TOKEN": got["HOTLINE_MEMBER_TOKEN"],
    }
    app = create_app(
        {
            "store": {"engine": "redis", "prefix": own_prefix},
            "redis": {"host": env["REDIS_HOST"], "port": int(env["REDIS_PORT"])},
        }
    )
    members = asyncio.run(app.resolve(Members))
    assert asyncio.run(members.find("work", "ns", "a")) is not None
    assert asyncio.run(members.find(DEFAULT_TENANT, "ns", "a")) is None
    assert run(["heartbeat"], mine) == 1  # no tenant: the key is no member's here
    assert "no such member" in capsys.readouterr().err
    mine["HOTLINE_TENANT"] = "work"
    assert run(["heartbeat"], mine) == 0
    assert run(["take"], mine) == 0
    assert run(["leave"], mine) == 0


def refusal(act: Callable[[], Any]) -> member_cli.Refused:
    with pytest.raises(member_cli.Refused) as caught:
        asyncio.run(act())
    return caught.value


def test_a_refusal_carries_its_status() -> None:
    def status_of(handler: Callable[[httpx2.Request], httpx2.Response]) -> Any:
        transport = member_cli._transport(
            {"HOTLINE_URL": "http://test"},
            lambda **kw: httpx2.Client(transport=httpx2.MockTransport(handler), **kw),
            None,
        )
        return refusal(
            lambda: transport.heartbeat("mbr_k", "mtk_t", member_cli.Heartbeat())
        )

    hotlines = {"error": "refused", "detail": "refused"}  # a Hotline route's body
    for status, text in member_cli.REFUSED.items():
        got = status_of(lambda request, s=status: httpx2.Response(s, json=hotlines))
        assert (got.status, str(got)) == (status, text)
    for status, text in member_cli.FOREIGN.items():
        got = status_of(lambda request, s=status: httpx2.Response(s))
        assert (got.status, str(got)) == (None, text)

    def unreachable(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down", request=request)

    got = status_of(unreachable)
    assert (got.status, str(got)) == (None, member_cli.UNREACHABLE)
    assert member_cli.Refused("x").status is None


def test_direct_refusals_carry_their_status(app: Any, loop: Loop, capsys: Any) -> None:
    setup = Setup(app, "store", loop)
    got = join(setup, capsys, name="box-s")
    key, token = got["HOTLINE_MEMBER_KEY"], got["HOTLINE_MEMBER_TOKEN"]

    async def members() -> OnLoop:
        return OnLoop(await app.resolve(Members), loop)

    transport = member_cli._transport({}, None, members)
    beat = member_cli.Heartbeat()
    unknown = refusal(lambda: transport.heartbeat("mbr_nope", token, beat))
    wrong = refusal(lambda: transport.heartbeat(key, "mtk_wrong", beat))
    assert (unknown.status, wrong.status) == (404, 403)


def test_a_transport_takes_its_own_timeout() -> None:
    seen: list[dict[str, Any]] = []

    def factory(**kw: Any) -> httpx2.Client:
        seen.append(kw)
        return httpx2.Client(
            transport=httpx2.MockTransport(lambda request: httpx2.Response(204)),
            **kw,
        )

    env = {"HOTLINE_URL": "http://test"}
    member_cli._transport(env, factory, None, timeout=2.0)
    member_cli._transport(env, factory, None)
    assert [kw["timeout"] for kw in seen] == [2.0, 10.0]

    transport = member_cli._transport(env, factory, None, timeout=2.0)
    calls: list[Any] = []
    real = transport._client.request
    transport._client.request = lambda *a, **kw: (  # type: ignore[method-assign]
        calls.append(kw.get("timeout")) or real(*a, **kw)
    )
    assert asyncio.run(transport.take("mbr_k", "mtk_t", 1, 5.0)) == []
    assert calls == [7.0]


def gateway(status: int, body: bytes = b"") -> member_cli.ClientFactory:
    """A client whose every call gets ``status`` and ``body`` from something in front
    of Hotline (a gateway, or whatever a wrong ``HOTLINE_URL`` names)."""

    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, content=body)

    return lambda **kw: httpx2.Client(transport=httpx2.MockTransport(answer), **kw)


GATEWAY_ENV = {
    "HOTLINE_URL": "http://test",
    "HOTLINE_MEMBER_KEY": "mbr_" + "0" * 32,
    "HOTLINE_MEMBER_TOKEN": "mtk_t",
}


def test_a_401_hints_at_hotline_token(capsys) -> None:
    for argv in (["join", "--namespace", "n", "--name", "a"], ["heartbeat"]):
        assert run(argv, GATEWAY_ENV, client_factory=gateway(401)) == 1
        err = capsys.readouterr().err
        assert "HOTLINE_TOKEN" in err and "unexpected" not in err, argv


def test_a_gateway_403_is_not_the_members_token(capsys) -> None:
    """Only the member route's own 403, ``{error, detail}``, is a token that is not
    current: a gateway's, whatever its body, is the gateway refusing."""
    for body in (b"", b"RBAC: access denied", b'{"message": "denied"}'):
        factory = gateway(403, body)
        assert run(["heartbeat"], GATEWAY_ENV, client_factory=factory) == 1
        err = capsys.readouterr().err
        assert OFF not in err and "HOTLINE_TOKEN" in err, body
        got = refusal(
            lambda f=factory: member_cli._transport(GATEWAY_ENV, f, None).heartbeat(
                "mbr_k", "mtk_t", member_cli.Heartbeat()
            )
        )
        assert got.status is None, body  # not Hotline's: a hook never reads it LOST


def test_a_join_at_a_wrong_url_is_not_no_such_member(capsys) -> None:
    for body in (b"Not Found", b"<html>404</html>", b'{"detail": "Not Found"}'):
        argv = ["join", "--namespace", "n", "--name", "a"]
        assert run(argv, GATEWAY_ENV, client_factory=gateway(404, body)) == 1
        err = capsys.readouterr().err
        assert "no such member" not in err and "HOTLINE_URL" in err, body


def test_hotline_s_own_403_and_404_keep_their_texts(setup: Setup, capsys) -> None:
    if setup.mode != "http":
        pytest.skip("the body shape is HTTP's")
    got = join(setup, capsys, name="box-own")
    wrong = setup.env(**mine(got) | {"HOTLINE_MEMBER_TOKEN": "mtk_wrong"})
    assert setup.cli(["heartbeat"], wrong) == 1
    assert capsys.readouterr().err == f"hotline member: {OFF}\n"
    gone = setup.env(**mine(got) | {"HOTLINE_MEMBER_KEY": "mbr_" + "0" * 32})
    assert setup.cli(["heartbeat"], gone) == 1
    assert "no such member" in capsys.readouterr().err


def test_an_unreachable_store_is_not_busy(capsys) -> None:
    """Direct mode: a Redis that can't be reached says so; a conflict is busy."""
    from kubed.mcp.store import StoreConflict, StoreUnavailable

    def failing(error: Exception) -> member_cli.MembersOf:
        class Down:
            async def register(self, *args: Any) -> Any:
                raise error

        async def members() -> Any:
            return Down()

        return members

    argv = ["join", "--namespace", "n", "--name", "a"]
    away = StoreUnavailable("the store at redis:6379 can't be reached: ConnectionError")
    assert run(argv, {}, members_of=failing(away)) == 1
    err = capsys.readouterr().err
    assert "can't be reached" in err and "busy" not in err and "redis" not in err
    assert run(argv, {}, members_of=failing(StoreConflict("x"))) == 1
    assert "busy" in capsys.readouterr().err
