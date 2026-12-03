"""Backends as an extension point: the entry-point group, what discovery refuses,
and a backend built by the container."""

from __future__ import annotations

import pathlib
import tomllib
from typing import ClassVar, Literal

import httpx2
import pytest

from kubed.hotline.backends import (
    GROUP,
    AgentConfig,
    Backend,
    BackendError,
    BackendRegistry,
    BackendTask,
    HttpAgentConfig,
    TurnResult,
    discover,
)
from kubed.hotline.backends.discovery import _checked
from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend
from kubed.hotline.config import HubSettings
from kubed.hotline.domain import TaskState
from kubed.hotline.main import create_app
from kubed.hotline.upstream.routes import resolve

pytestmark = pytest.mark.unit

PYPROJECT = pathlib.Path(__file__).resolve().parent.parent / "pyproject.toml"


class EchoAgent(HttpAgentConfig):
    kind: Literal["echo"]
    shout: bool = False


class EchoBackend(Backend[EchoAgent]):
    """What another distribution would ship: an interface and nothing else."""

    kind: ClassVar[str] = "echo"
    config = EchoAgent

    def __init__(self, client: httpx2.AsyncClient, hub: HubSettings) -> None:
        self.client, self.hub = client, hub

    async def send(self, agent, task, text, *, progress=None) -> TurnResult:
        return TurnResult(
            state=TaskState.COMPLETED,
            status_message=text.upper() if agent.shout else text,
        )


class Task:
    task_id = "tsk_1"
    backend_state: ClassVar[dict] = {}
    pending_inputs: ClassVar[list] = []


def test_the_built_in_is_registered_through_the_group_like_any_other() -> None:
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]
    assert project["entry-points"][GROUP] == {
        "openai_responses": "kubed.hotline.backends.openai_responses:OpenAIResponsesBackend"
    }
    assert discover() == {"openai_responses": OpenAIResponsesBackend}


def test_an_entry_of_the_config_is_typed_by_its_kind(mcp) -> None:
    agent = mcp.config.agents[0]
    assert type(agent) is OpenAIResponsesBackend.config
    assert agent.continuity == "previous_response_id"


def test_discovery_accepts_a_well_formed_backend() -> None:
    assert _checked("echo", "tests:EchoBackend", EchoBackend) is EchoBackend


def test_discovery_refuses_what_is_not_a_backend() -> None:
    with pytest.raises(BackendError, match="not a Backend subclass"):
        _checked("echo", "tests:object", object)


def test_discovery_refuses_a_name_that_is_not_the_kind() -> None:
    with pytest.raises(BackendError, match="must set kind = 'other'"):
        _checked("other", "tests:EchoBackend", EchoBackend)


def test_discovery_refuses_a_config_that_does_not_narrow_kind() -> None:
    class Loose(EchoBackend):
        config = AgentConfig

    with pytest.raises(BackendError, match=r"kind: Literal\['echo'\]"):
        _checked("echo", "tests:Loose", Loose)


async def test_the_container_builds_a_backend_with_what_its_init_asks_for() -> None:
    mcp = create_app()
    mcp.singleton(EchoBackend)
    agent = EchoAgent(
        name="echo",
        description="d",
        kind="echo",
        url="http://x.example.com",
        shout=True,
    )
    registry = BackendRegistry(
        [agent], {"echo": EchoBackend}, lambda cls: resolve(mcp, cls)
    )

    line = await registry.line("echo")

    assert isinstance(line.backend.client, httpx2.AsyncClient)
    assert line.backend.hub is mcp.config.hub
    assert isinstance(Task(), BackendTask)
    assert (await line.send(Task(), "hi")).status_message == "HI"
    assert (await registry.line("echo")).backend is line.backend, "one per kind"


async def test_a_configured_agent_reaches_its_backend(mcp) -> None:
    registry = await resolve(mcp, BackendRegistry)
    line = await registry.line("assistant")
    assert isinstance(line.backend, OpenAIResponsesBackend)
    assert line.agent.name == "assistant"
    with pytest.raises(KeyError):
        await registry.line("nobody")


async def test_a_test_replaces_a_backend_with_an_override(mcp) -> None:
    fake = EchoBackend.__new__(EchoBackend)
    mcp.override(OpenAIResponsesBackend, fake)
    registry = await resolve(mcp, BackendRegistry)
    assert (await registry.line("assistant")).backend is fake
