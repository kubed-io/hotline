"""The entry point: commands, help and the exit code of a config that doesn't load."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

import httpx2
import pytest

from kubed.hotline.main import cli, create_app
from kubed.hotline.names import package_version

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parent.parent


def test_schema_prints_the_composed_config(capsys) -> None:
    assert cli(["schema"], {}) == 0
    schema = json.loads(capsys.readouterr().out)
    assert {
        "backends",
        "agents",
        "transport",
        "server",
        "hub",
        "a2a",
        "members",
        "telemetry",
        "delivery",
        "logging",
        "store",
        "redis",
    } <= set(schema["properties"])
    assert "serving" not in schema["properties"]
    assert "OpenAIResponsesConfig" in schema["$defs"], "each kind's own fields"


def test_help_lists_every_item_with_its_flag_and_env(capsys) -> None:
    assert cli(["--help"], {}) == 0
    out = capsys.readouterr().out
    assert out.startswith("usage: hotline [<command>]")
    lines = out.splitlines()
    for flag, env in (
        ("--agents", "HOTLINE_AGENTS"),
        ("--hub-max-wait", "HUB_MAX_WAIT"),
    ):
        assert any(flag in line and env in line for line in lines), flag


def test_version_is_the_distributions(capsys) -> None:
    assert cli(["--version"], {}) == 0
    assert capsys.readouterr().out == f"hotline {package_version()}\n"


def test_a_config_that_does_not_load_exits_2_with_no_traceback(capsys) -> None:
    """CFG-12: the whole message, its first line prefixed once (kubed-mcp CLI-7)."""
    assert cli(["--hub-task-ttl", "0", "--nope", "1"], {}) == 2
    err = capsys.readouterr().err
    first, *rest = err.splitlines()
    assert first.startswith("hotline: ")
    assert rest and all(line.startswith("  ") for line in rest)
    assert any("hub.task_ttl" in line for line in rest)
    assert "Traceback" not in err


def test_a_plain_hotline_serves_stdio() -> None:
    assert create_app().config.transport == "stdio"


@pytest.mark.parametrize("config", [{"nope": 1}, {"serving": {"port": 8000}}])
def test_an_unknown_key_fails_the_load(config: dict) -> None:
    with pytest.raises(ValueError, match=next(iter(config))):
        create_app(config)


async def test_the_probes_answer_once_started() -> None:
    """kubed-mcp's health built-in owns them; a second /health fails the boot."""
    asgi = create_app().server.http_app()
    async with asgi.router.lifespan_context(asgi):
        transport = httpx2.ASGITransport(app=asgi)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
            for path in ("/started", "/health", "/ready"):
                assert (await c.get(path)).status_code == 200, path


def test_schema_loads_no_fastmcp() -> None:
    """The compose stage imports no FastMCP (kubed-mcp CLI-4)."""
    code = (
        "import sys, io, contextlib\n"
        "from kubed.hotline.main import cli\n"
        "with contextlib.redirect_stdout(io.StringIO()):\n"
        "    cli(['schema'], {})\n"
        "sys.exit(1 if 'fastmcp' in sys.modules else 0)\n"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def test_generated_is_current() -> None:
    from kubed.mcp.generate import main as generate

    out = str(REPO / "generated")
    assert generate(["kubed.hotline.main:create_app", "--check", "--out", out]) == 0, (
        "generated/ is stale: run "
        "`python -m kubed.mcp.generate kubed.hotline.main:create_app --write`"
    )


def test_serve_is_the_default_command(capsys) -> None:
    assert cli(["serve", "--port", "nine"], {}) == 2
    named = capsys.readouterr().err
    assert cli(["--port", "nine"], {}) == 2
    assert capsys.readouterr().err == named
    assert "server.port (arg --port)" in named


def test_help_lists_the_member_command(capsys) -> None:
    assert cli(["--help"], {}) == 0
    assert any(
        line.lstrip().startswith("member")
        for line in capsys.readouterr().out.splitlines()
    )


def test_member_take_loads_neither_fastmcp_nor_the_hub() -> None:
    """``hotline member take`` over HTTP is a light client: it imports neither FastMCP
    nor the hub (a hook runs it on every prompt). It is the member CLI that runs, not
    only ``schema``."""
    code = (
        "import sys, io, contextlib\n"
        "from kubed.hotline.main import cli\n"
        "env = {'HOTLINE_URL': 'http://127.0.0.1:1/',\n"
        "       'HOTLINE_MEMBER_KEY': 'mbr_' + '0' * 32,\n"
        "       'HOTLINE_MEMBER_TOKEN': 'mtk_x'}\n"
        "err = io.StringIO()\n"
        "with contextlib.redirect_stderr(err):\n"
        "    code = cli(['member', 'take'], env)\n"
        "assert code == 1 and 'unreachable' in err.getvalue(), (code, err.getvalue())\n"
        "bad = [m for m in ('fastmcp', 'kubed.hotline.hub') if m in sys.modules]\n"
        "sys.exit(f'imported: {bad}' if bad else 0)\n"
    )
    ran = subprocess.run(
        [sys.executable, "-c", code], check=False, capture_output=True, text=True
    )
    assert ran.returncode == 0, ran.stderr


def test_hook_is_a_command_of_its_own(monkeypatch) -> None:
    from kubed.hotline import hooks

    seen = []
    monkeypatch.setattr(hooks, "handle", lambda event, env: seen.append(event) or 0)
    assert cli(["hook", "claude", "Stop"], {}) == 0
    assert seen == ["Stop"]


@pytest.mark.parametrize("argv", [["hook"], ["hook", "claude", "Bogus"]])
def test_a_bad_hook_command_line_exits_1_with_usage(argv, capsys) -> None:
    """Never 2, which blocks a ``Stop`` or a prompt."""
    from kubed.hotline import hooks

    assert cli(argv, {}) == 1
    assert capsys.readouterr().err.strip() == hooks.USAGE


def test_help_lists_the_hook_command(capsys) -> None:
    assert cli(["--help"], {}) == 0
    assert any(
        line.lstrip().startswith("hook")
        for line in capsys.readouterr().out.splitlines()
    )


def test_a_hook_loads_neither_fastmcp_nor_the_hub(tmp_path) -> None:
    """A hook runs on every prompt: it is a light client."""
    code = (
        "import sys, io, contextlib, json, os\n"
        "from kubed.hotline.main import cli\n"
        "env = {'HOTLINE_URL': 'http://127.0.0.1:1/',\n"
        "       'XDG_STATE_HOME': os.environ['XDG_STATE_HOME']}\n"
        "sys.stdin = io.StringIO(json.dumps({'session_id': 'S'}))\n"
        "out = io.StringIO()\n"
        "with contextlib.redirect_stdout(out):\n"
        "    rc = cli(['hook', 'claude', 'PostToolBatch'], env)\n"
        "assert rc == 0 and out.getvalue() == '', (rc, out.getvalue())\n"
        "bad = [m for m in ('fastmcp', 'kubed.hotline.hub') if m in sys.modules]\n"
        "sys.exit(f'imported: {bad}' if bad else 0)\n"
    )
    ran = subprocess.run(
        [sys.executable, "-c", code],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "XDG_STATE_HOME": str(tmp_path)},
    )
    assert ran.returncode == 0, ran.stderr
    assert (tmp_path / "hotline/hooks/claude/S.json").is_file()
