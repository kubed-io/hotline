"""An `a2a` backends entry and its agents, as the config loads them (CFG-15)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from kubed.hotline.backends import BackendRegistry
from kubed.hotline.main import build, create_app
from tests.fakes import load_file

pytestmark = pytest.mark.unit

# CFG-15's example, its kagent half.
KAGENT: dict[str, Any] = {
    "name": "kagent",
    "kind": "a2a",
    "card_url": "https://gateway.example.com/kagent/agents/{namespace}/{name}"
    "/.well-known/agent-card.json",
}
FOO: dict[str, Any] = {
    "namespace": "kagent",
    "name": "foo",
    "description": "Runs cluster checks.",
    "backend": "kagent",
}


async def test_the_kagent_entry_of_cfg_15_loads() -> None:
    registry = await create_app({"backends": [KAGENT], "agents": [FOO]}).resolve(
        BackendRegistry
    )
    foo = registry.resolved("foo", "kagent")
    assert foo.card_url == (
        "https://gateway.example.com/kagent/agents/kagent/foo/.well-known/agent-card.json"
    )
    assert (foo.card_ttl, foo.headers, foo.sender) == (3600, {}, False)
    line = await registry.line("foo", "kagent")
    assert line.capabilities.approvals is False, "BCK-30 is not built"


@pytest.mark.parametrize(
    ("backend", "agent", "refused", "quoted"),
    [
        (
            {"card_url": "https://bot:hunter2@gateway.example.com/x"},
            {},
            r"backends\[0\]\.a2a\.card_url.*put it in auth",
            "hunter2",
        ),
        ({"card_ttl": 0}, {}, r"backends\[0\]\.a2a\.card_ttl.*greater than 0", None),
        ({}, {"card_ttl": 60}, "card_ttl is not a per-agent setting of a2a", None),
    ],
    ids=["userinfo", "card-ttl-zero", "agent-card-ttl"],
)
def test_an_entry_cfg_15_refuses_fails_the_load(
    backend: dict[str, Any], agent: dict[str, Any], refused: str, quoted: str | None
) -> None:
    with pytest.raises(ValueError, match=refused) as info:
        create_app({"backends": [{**KAGENT, **backend}], "agents": [{**FOO, **agent}]})
    assert quoted is None or quoted not in str(info.value)


def test_a_header_is_a_reference_read_where_it_is_used(tmp_path) -> None:
    """CFG-21: a reference that finds nothing still loads; one that finds its
    variable is a secret."""
    headers = {"x-user-id": "env://USER_ID", "x-team": "ops"}
    text = json.dumps({"backends": [{**KAGENT, "headers": headers}], "agents": [FOO]})
    app = build(load_file(tmp_path, text))
    (entry,) = app.config.backends
    assert entry.headers["x-team"] == "ops"
    found = load_file(tmp_path, text, USER_ID="hotline").config.backends[0]
    assert found.headers["x-user-id"].get_secret_value() == "hotline"


async def test_an_agent_sets_its_own_sender_timeout_and_job_timeout() -> None:
    own = {**FOO, "sender": True, "timeout": 900, "job_timeout": 7200}
    bar = {**FOO, "name": "bar"}
    registry = await create_app({"backends": [KAGENT], "agents": [own, bar]}).resolve(
        BackendRegistry
    )
    foo, neighbour = (
        registry.resolved("foo", "kagent"),
        registry.resolved("bar", "kagent"),
    )
    assert (foo.sender, foo.timeout, foo.job_timeout) == (True, 900, 7200)
    assert (neighbour.sender, neighbour.timeout, neighbour.job_timeout) == (
        False,
        300,
        3600,
    )
