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
    AgentEntry,
    Backend,
    BackendConfig,
    BackendError,
    BackendRegistry,
    BackendTask,
    HttpBackendConfig,
    TurnResult,
    discover,
)
from kubed.hotline.backends.discovery import _checked
from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend
from kubed.hotline.config import HubSettings
from kubed.hotline.domain import TaskState
from kubed.hotline.main import create_app

pytestmark = pytest.mark.unit

PYPROJECT = pathlib.Path(__file__).resolve().parent.parent / "pyproject.toml"


class EchoConfig(HttpBackendConfig):
    kind: Literal["echo"]
    shout: bool = False


class EchoBackend(Backend[EchoConfig]):
    """What another distribution would ship: an interface and nothing else."""

    kind: ClassVar[str] = "echo"
    config = EchoConfig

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
    backend = mcp.config.backends[0]
    assert type(backend) is OpenAIResponsesBackend.config
    assert backend.continuity == "previous_response_id"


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
        config = BackendConfig

    with pytest.raises(BackendError, match=r"kind: Literal\['echo'\]"):
        _checked("echo", "tests:Loose", Loose)


async def test_the_container_builds_a_backend_with_what_its_init_asks_for() -> None:
    mcp = create_app()
    mcp.singleton(EchoBackend)
    registry = BackendRegistry(
        [EchoConfig(name="echo", kind="echo", url="http://x.example.com", shout=True)],
        [AgentEntry(name="echo", description="d", backend="echo")],
        {"echo": EchoBackend},
        lambda cls: mcp.resolve(cls),
    )

    line = await registry.line("echo")

    assert isinstance(line.backend.client, httpx2.AsyncClient)
    assert line.backend.hub is mcp.config.hub
    assert isinstance(Task(), BackendTask)
    assert (await line.send(Task(), "hi")).status_message == "HI"
    assert (await registry.line("echo")).backend is line.backend, "one per kind"


async def test_a_configured_agent_reaches_its_backend(mcp) -> None:
    registry = await mcp.resolve(BackendRegistry)
    line = await registry.line("assistant")
    assert isinstance(line.backend, OpenAIResponsesBackend)
    assert line.agent.name == "assistant"
    assert line.agent.url == "http://agents.example.com/assistant/responses"
    with pytest.raises(KeyError):
        await registry.line("nobody")


async def test_a_test_replaces_a_backend_with_an_override(mcp) -> None:
    fake = EchoBackend.__new__(EchoBackend)
    mcp.override(OpenAIResponsesBackend, fake)
    registry = await mcp.resolve(BackendRegistry)
    assert (await registry.line("assistant")).backend is fake
