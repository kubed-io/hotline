"""Notifiers as an extension point (MAIL-38, PKG-12): the ``notifiers`` config
(CFG-19, MAIL-41), the shipped ``webhook`` (MAIL-39), discovery and the registry."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any, ClassVar, Literal

import anyio
import httpx2
import pytest
from kubed.mcp import load_config
from kubed.mcp.entrypoints import Implementations

from kubed.hotline.domain import Notification, Sender
from kubed.hotline.main import components, create_app
from kubed.hotline.notifiers import (
    NOTIFIERS,
    Notifier,
    NotifierConfig,
    NotifierRegistry,
    NotifyFailed,
    discover_notifiers,
)
from kubed.hotline.notifiers.webhook import WebhookConfig, WebhookNotifier
from tests.fakes import load_file

pytestmark = pytest.mark.unit

URL = "https://ci.example.com/hooks/agent-mail"

WEBHOOK: dict[str, Any] = {"kind": "webhook", "addresses": "web/*", "url": URL}

BACKEND: dict[str, Any] = {
    "name": "main",
    "kind": "openai_responses",
    "url": "https://agents.example.com/responses",
}

NOTIFICATION = Notification.model_validate(
    {
        "tenant": "default",
        "address": "web/code-12",
        "waiting": 1,
        "task_id": "tsk_1",
        "from": {"name": "docs", "subject": None, "username": None},
        "notification_id": "ntf_1",
        "repeat": 0,
    }
)


def webhook(**more: Any) -> WebhookConfig:
    return WebhookConfig.model_validate({**WEBHOOK, **more})


def client(handler: Any) -> httpx2.AsyncClient:
    """What the server hands every notifier, on a mock network."""
    return httpx2.AsyncClient(
        transport=httpx2.MockTransport(handler), follow_redirects=False
    )


# The config (CFG-19, MAIL-41).


def test_a_webhook_entry_loads_and_an_unknown_kind_fails() -> None:
    entry = create_app({"notifiers": [WEBHOOK]}).config.notifiers[0]
    assert type(entry) is WebhookConfig
    assert (entry.kind, entry.addresses, entry.url) == ("webhook", "web/*", URL)
    assert (entry.auth.type, entry.timeout) == ("none", 10)
    loaded = load_config(
        components=components(),
        argv=[],
        environ={"HOTLINE_NOTIFIERS": json.dumps([WEBHOOK])},
    ).config
    assert loaded.notifiers == [entry]
    with pytest.raises(ValueError, match=r"notifiers\[0\]\.kind"):
        create_app({"notifiers": [{**WEBHOOK, "kind": "pager"}]})


def test_addresses_with_an_alias_or_a_label_item_fail_naming_the_entry_by_position() -> (
    None
):
    aliased = {**WEBHOOK, "addresses": "web/*, d=web/docs"}
    with pytest.raises(
        ValueError, match=r"notifiers\[1\]\.addresses .*item 2 can't give an alias"
    ) as refused:
        create_app({"notifiers": [WEBHOOK, aliased]})
    assert "web/docs" not in str(refused.value)

    labelled = {**WEBHOOK, "addresses": "web/*;label:team=ops"}
    with pytest.raises(
        ValueError, match=r"notifiers\[0\]\.addresses .*item 1 can't name a label"
    ) as refused:
        create_app({"notifiers": [labelled]})
    assert "team" not in str(refused.value)


def test_an_exact_address_of_a_configured_agent_fails_and_a_glob_passes() -> None:
    # Disabled, and in another tenant only: still the configured agent's name.
    agent = {
        "name": "assistant",
        "description": "d",
        "backend": "main",
        "enabled": False,
        "tenants": ["work"],
    }
    exact = {**WEBHOOK, "addresses": "web/*, default/assistant"}
    with pytest.raises(
        ValueError, match=r"notifiers\[1\]\.addresses item 2 names a configured agent"
    ):
        create_app(
            {"backends": [BACKEND], "agents": [agent], "notifiers": [WEBHOOK, exact]}
        )

    glob = {**WEBHOOK, "addresses": "*"}
    config = create_app(
        {"backends": [BACKEND], "agents": [agent], "notifiers": [glob]}
    ).config
    assert config.notifiers[0].addresses == "*"


def test_a_full_address_in_addresses_fails_naming_the_entry_by_position() -> None:
    """CFG-19: a full address names one inbox, and a notifier covers names."""
    full = {**WEBHOOK, "addresses": "web/*, web/docs@dana.claude"}
    with pytest.raises(
        ValueError, match=r"notifiers\[1\]\.addresses .*item 2 is a full address"
    ) as refused:
        create_app({"notifiers": [WEBHOOK, full]})
    assert "dana" not in str(refused.value)
    for joined in ("web/docs;web/docs@claude", "x;docs@claude"):
        with pytest.raises(
            ValueError, match=r"notifiers\[0\]\.addresses .*item 1 is a full address"
        ):
            create_app({"notifiers": [{**WEBHOOK, "addresses": joined}]})


OIDC = {
    "issuer": "https://id.example.com",
    "audience": "hotline",
    "jwks_uri": "https://id.example.com/jwks",
}


def test_listener_is_required_with_oidc() -> None:
    """CFG-19, MAIL-26: with OIDC a covered name is its listener's."""
    listening = {**WEBHOOK, "listener": "ci-runner"}
    loaded = create_app({"oidc": OIDC, "notifiers": [listening]}).config
    assert loaded.notifiers[0].listener == "ci-runner"
    with pytest.raises(
        ValueError, match=r"notifiers\[1\]\.listener is required while oidc\.issuer"
    ):
        create_app({"oidc": OIDC, "notifiers": [listening, WEBHOOK]})
    with pytest.raises(ValueError, match=r"notifiers\[0\]\.listener"):
        create_app({"oidc": OIDC, "notifiers": [{**WEBHOOK, "listener": " "}]})


def test_listener_is_refused_without_oidc() -> None:
    """CFG-19: without OIDC every caller is the listener, so none is named."""
    listening = {**WEBHOOK, "listener": "ci-runner"}
    assert create_app({"notifiers": [WEBHOOK]}).config.notifiers[0].listener is None
    with pytest.raises(
        ValueError, match=r"notifiers\[1\]\.listener is set but oidc\.issuer is not"
    ) as refused:
        create_app({"notifiers": [WEBHOOK, listening]})
    assert "ci-runner" not in str(refused.value)


def test_a_webhook_url_with_userinfo_or_a_placeholder_fails() -> None:
    with pytest.raises(
        ValueError, match=r"notifiers\[0\]\.url .*must not embed a credential"
    ) as refused:
        create_app({"notifiers": [{**WEBHOOK, "url": "https://u:pw@ci.example.com/"}]})
    assert "pw" not in str(refused.value)
    with pytest.raises(
        ValueError, match=r"notifiers\[0\]\.url .*must not hold a placeholder"
    ):
        create_app({"notifiers": [{**WEBHOOK, "url": "https://ci.example.com/{id}"}]})


# The webhook (MAIL-39).


async def test_the_webhook_posts_the_notification_with_its_auth() -> None:
    entry = webhook(auth={"type": "bearer", "token": "tok-1"})
    sent: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(204)

    notification = Notification(
        tenant="work",
        address="web/code-12",
        waiting=2,
        task_id="tsk_9",
        from_=Sender(name="ops/docs", subject="u-1", username="dana"),
        notification_id="ntf_7",
        repeat=1,
    )
    async with client(answer) as http:
        await WebhookNotifier(http).notify(entry, notification)

    (request,) = sent
    assert (request.method, str(request.url)) == ("POST", URL)
    assert request.headers["Authorization"] == "Bearer tok-1"
    assert json.loads(request.content) == {
        "tenant": "work",
        "address": "web/code-12",
        "waiting": 2,
        "task_id": "tsk_9",
        "from": {"name": "ops/docs", "subject": "u-1", "username": "dana"},
        "notification_id": "ntf_7",
        "repeat": 1,
    }


async def test_a_missing_notifier_token_is_a_failed_send(tmp_path) -> None:
    """CFG-21: a token that finds nothing sends no request."""
    auth = {"type": "bearer", "token": "env://NOPE"}
    text = json.dumps({"notifiers": [{**WEBHOOK, "auth": auth}]})
    [entry] = load_file(tmp_path, text).config.notifiers
    sent: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(204)

    async with client(answer) as http:
        with pytest.raises(NotifyFailed) as failed:
            await WebhookNotifier(http).notify(entry, NOTIFICATION)
    assert str(failed.value) == "no credential"
    assert sent == []


class Unreadable(httpx2.AsyncByteStream):
    """A body that fails whoever reads it."""

    async def __aiter__(self) -> AsyncIterator[bytes]:
        raise AssertionError("the body was read")
        yield b""  # pragma: no cover - makes this a generator


async def test_any_2xx_delivers_and_the_body_is_not_read() -> None:
    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            202, headers={"Content-Type": "text/plain"}, stream=Unreadable()
        )

    async with client(answer) as http:
        await WebhookNotifier(http).notify(webhook(), NOTIFICATION)


async def test_a_non_2xx_raises_notify_failed_naming_only_the_status() -> None:
    asked: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        asked.append(request)
        if request.url.path == "/moved":
            return httpx2.Response(302, headers={"Location": URL})
        return httpx2.Response(503, text="down for maintenance at ci.example.com")

    entry = webhook(url=f"{URL}?key=secret")
    async with client(answer) as http:
        with pytest.raises(NotifyFailed) as failed:
            await WebhookNotifier(http).notify(entry, NOTIFICATION)
        assert str(failed.value) == "answered 503"

        # A redirect is not followed: one request, and it fails.
        moved = webhook(url="https://ci.example.com/moved")
        with pytest.raises(NotifyFailed) as failed:
            await WebhookNotifier(http).notify(moved, NOTIFICATION)
        assert str(failed.value) == "answered 302"
    assert [r.url.path for r in asked] == ["/hooks/agent-mail", "/moved"]


async def test_a_webhook_that_hangs_past_its_timeout_raises_in_time() -> None:
    # A real-time contract (MAIL-38): a notifier that hangs is cut at its timeout.
    async def hang(request: httpx2.Request) -> httpx2.Response:
        await anyio.sleep(60)
        return httpx2.Response(200)

    async with client(hang) as http:
        started = time.monotonic()
        with pytest.raises(NotifyFailed) as failed:
            await WebhookNotifier(http).notify(webhook(timeout=0.1), NOTIFICATION)
    assert time.monotonic() - started < 20  # not the minute it hangs
    assert str(failed.value) == "TimeoutError"


async def test_no_log_holds_the_url_or_the_token(caplog, debug_logging) -> None:
    entry = {
        **WEBHOOK,
        "url": "https://hooks.example.com/notify?key=secret",
        "auth": {"type": "bearer", "token": "tok-secret"},
    }
    # Built and logging as the server does at --log-level debug.
    mcp = create_app({"notifiers": [entry]})
    debug_logging()
    answers = iter([httpx2.Response(200)])

    def answer(request: httpx2.Request) -> httpx2.Response:
        for response in answers:
            return response
        raise httpx2.ConnectError("[Errno -2] Name or service not known")

    async with client(answer) as http:
        mcp.override(httpx2.AsyncClient, http)
        registry = await mcp.resolve(NotifierRegistry)
        with caplog.at_level(logging.DEBUG):
            await registry.send(0, NOTIFICATION)
            with pytest.raises(NotifyFailed) as failed:
                await registry.send(0, NOTIFICATION)

    assert logging.getLogger("kubed.hotline").isEnabledFor(logging.DEBUG)
    assert str(failed.value) == "ConnectError"
    for secret in ("hooks.example.com", "key=secret", "tok-secret"):
        assert secret not in caplog.text
        assert secret not in str(failed.value)


# Discovery and the registry (MAIL-38, PKG-12).


class PageConfig(NotifierConfig):
    kind: Literal["test"]


class PageNotifier(Notifier[PageConfig]):
    """What another distribution would ship."""

    kind: ClassVar[str] = "test"
    config = PageConfig

    def __init__(self, client: httpx2.AsyncClient) -> None:
        self.client = client
        self.paged: list[tuple[PageConfig, Notification]] = []

    async def notify(self, entry: PageConfig, notification: Notification) -> None:
        self.paged.append((entry, notification))


async def test_another_distribution_adds_a_notifier() -> None:
    mcp = create_app()
    entry = PageConfig(kind="test", addresses="web/*")
    with NOTIFIERS.add("test", PageNotifier):
        assert discover_notifiers()["test"] is PageNotifier
        implementations = await mcp.resolve(Implementations[Notifier])
        registry = NotifierRegistry([entry], implementations.load)
        await registry.send(0, NOTIFICATION)
        built = await implementations.load("test")
    assert isinstance(built, PageNotifier)
    assert isinstance(built.client, httpx2.AsyncClient)
    assert built.paged == [(entry, NOTIFICATION)]
    assert "test" not in discover_notifiers()

    class Loose(PageNotifier):
        config = NotifierConfig

    with NOTIFIERS.add("test", Loose), pytest.raises(TypeError, match="Literal"):
        discover_notifiers()


async def test_the_registry_lists_each_entry_whose_addresses_cover_a_name() -> None:
    exact = {**WEBHOOK, "addresses": "web/docs"}
    glob = {**WEBHOOK, "addresses": "web/*, ops/*"}
    mcp = create_app({"notifiers": [exact, glob]})
    first, second = mcp.config.notifiers
    registry = await mcp.resolve(NotifierRegistry)

    assert registry.covering("web", "docs") == [(0, first), (1, second)]
    assert registry.covering("web", "code-12") == [(1, second)]
    assert registry.covering("ops", "pager") == [(1, second)]
    assert registry.covering("default", "docs") == []
    assert registry.covers("web", "code-12")
    assert not registry.covers("default", "docs")
