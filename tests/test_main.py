"""The entry point: commands, help and the exit code of a config that doesn't load."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from kubed.hotline.main import cli, create_app

pytestmark = pytest.mark.unit


def test_schema_prints_the_composed_config(capsys) -> None:
    assert cli(["schema"], {}) == 0
    schema = json.loads(capsys.readouterr().out)
    assert {"agents", "serving", "hub", "a2a", "telemetry", "delivery"} <= set(
        schema["properties"]
    )
    assert "OpenAIResponsesAgent" in schema["$defs"], "each kind's own fields"


def test_help_lists_every_item_with_its_flag_and_env(capsys) -> None:
    assert cli(["--help"], {"CONFIG_FILE": "/nowhere.yaml"}) == 0
    out = capsys.readouterr().out
    assert "usage: hotline [serve|schema]" in out
    for flag, env in (
        ("--agents", "HOTLINE_AGENTS"),
        ("--hub-max-wait", "HUB_MAX_WAIT"),
    ):
        assert f"{flag}  (env {env})" in out


def test_a_config_that_does_not_load_exits_2_with_no_traceback(capsys) -> None:
    assert cli(["--hub-task-ttl", "0", "--nope", "1"], {}) == 2
    err = capsys.readouterr().err
    assert err and all(line.startswith("hotline: ") for line in err.splitlines())
    assert "Traceback" not in err


def test_the_defaults_serve_http_on_every_address() -> None:
    serving = create_app().config.serving
    assert (serving.transport, serving.host, serving.port) == ("http", "0.0.0.0", 8000)


def test_an_unknown_key_fails_the_load() -> None:
    with pytest.raises(ValueError, match="store"):
        create_app({"store": {"url": "memory://"}})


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
