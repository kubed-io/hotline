"""Backends as an extension point: the entry-point group, what discovery refuses,
and a backend built by the container."""

from __future__ import annotations

import functools
import pathlib
import tomllib
from typing import ClassVar, Literal

import httpx2
import pytest
from kubed.mcp.entrypoints import Implementations

from kubed.hotline.backends import (
    BACKENDS,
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
from kubed.hotline.backends.a2a import A2ABackend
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


class Unregistered:
    """Nothing registers it."""


class Task:
    task_id = "tsk_1"
    context_id = "ctx_1"
    caller = "default/alice"
    tenant = "default"
    backend_state: ClassVar[dict] = {}
    pending_inputs: ClassVar[list] = []


def test_the_built_ins_are_registered_through_the_group_like_any_other() -> None:
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]
    assert project["entry-points"][GROUP] == {
        "openai_responses": "kubed.hotline.backends.openai_responses:OpenAIResponsesBackend",
        "a2a": "kubed.hotline.backends.a2a:A2ABackend",
    }
    assert discover() == {
        "openai_responses": OpenAIResponsesBackend,
        "a2a": A2ABackend,
    }


def test_an_entry_of_the_config_is_typed_by_its_kind(mcp) -> None:
    backend = mcp.config.backends[0]
    assert type(backend) is OpenAIResponsesBackend.config
    assert backend.continuity == "previous_response_id"


def test_discovery_accepts_a_well_formed_backend() -> None:
    with BACKENDS.add("echo", EchoBackend):
        assert discover()["echo"] is EchoBackend
    assert "echo" not in discover()


def test_discovery_refuses_what_is_not_a_backend() -> None:
    with pytest.raises(
        TypeError,
        match=r"^backends\.hotline\.kubed\.io: 'echo' is not a subclass of Backend "
        r"\(registered by an addition\)",
    ):
        BACKENDS.add("echo", object)


def test_discovery_refuses_a_name_that_is_not_the_kind() -> None:
    with pytest.raises(
        TypeError,
        match=r"^backends\.hotline\.kubed\.io: 'other' has 'kind' = 'echo', which is "
        r"not its entry name",
    ):
        BACKENDS.add("other", EchoBackend)


def test_discovery_refuses_a_config_that_does_not_narrow_kind() -> None:
    class Loose(EchoBackend):
        config = BackendConfig

    with (
        BACKENDS.add("echo", Loose),
        pytest.raises(
            BackendError,
            match=r"^backend 'echo' \(an added implementation\): BackendConfig must "
            r"declare kind: Literal\['echo'\]",
        ),
    ):
        discover()


def test_discovery_refuses_a_config_that_is_not_a_backend_config() -> None:
    class Untyped(EchoBackend):
        config = dict

    with (
        BACKENDS.add("echo", Untyped),
        pytest.raises(
            BackendError,
            match=r"^backend 'echo' \(an added implementation\): config must subclass "
            r"BackendConfig$",
        ),
    ):
        discover()


def test_discovery_refuses_agent_fields_its_config_lacks() -> None:
    class Unheard(EchoBackend):
        agent_fields = ("shout", "volume")

    with (
        BACKENDS.add("echo", Unheard),
        pytest.raises(
            BackendError,
            match=r"^backend 'echo' \(an added implementation\): agent_fields names "
            r"volume, which EchoConfig does not have$",
        ),
    ):
        discover()


async def test_a_backend_that_cannot_be_built_names_its_group() -> None:
    class Needy(EchoBackend):
        kind: ClassVar[str] = "needy"

        def __init__(self, nothing: Unregistered) -> None:
            self.nothing = nothing

    mcp = create_app()
    with BACKENDS.add("needy", Needy):
        implementations = await mcp.resolve(Implementations[Backend])
        with pytest.raises(
            TypeError,
            match=r"^backends\.hotline\.kubed\.io is a singleton group: "
            r"test_a_backend_that_cannot_be_built_names_its_group\.<locals>\.Needy "
            r"needs 'nothing', which has no registered type and no default "
            r"\(an added implementation\)$",
        ):
            await implementations.load("needy")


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
    assert line.backend.client.follow_redirects is False
    assert line.backend.hub is mcp.config.hub
    assert isinstance(Task(), BackendTask)
    assert (await line.send(Task(), "hi")).status_message == "HI"
    assert (await registry.line("echo")).backend is line.backend, "one per kind"


async def test_one_backend_is_built_for_every_agent_of_its_kind(
    mcp, monkeypatch
) -> None:
    """BCK-23: one instance serves every agent of its kind, built through the
    container's ``Implementations[Backend]`` on the first use of such an agent."""
    original = OpenAIResponsesBackend.__init__
    built: list[object] = []

    @functools.wraps(original)
    def counting(self, *args, **kwargs) -> None:
        original(self, *args, **kwargs)
        built.append(self)

    monkeypatch.setattr(OpenAIResponsesBackend, "__init__", counting)
    registry = await mcp.resolve(BackendRegistry)
    first = await registry.line("assistant")
    second = await registry.line("reviewer")
    third = await registry.line("assistant")

    assert isinstance(first.backend, OpenAIResponsesBackend)
    assert first.backend is second.backend is third.backend
    assert built == [first.backend], "__init__ ran once"


async def test_the_registry_gives_an_agents_resolved_config_unbuilt() -> None:
    async def build(cls: type[Backend]) -> Backend:
        pytest.fail("resolved builds nothing")

    registry = BackendRegistry(
        [EchoConfig(name="echo", kind="echo", url="http://x.example.com", shout=True)],
        [AgentEntry(name="echo", description="d", backend="echo")],
        {"echo": EchoBackend},
        build,
    )

    assert registry.resolved("echo").shout is True
    assert registry.resolved("echo").name == "echo"
    with pytest.raises(KeyError):
        registry.resolved("echo", "ops")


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
