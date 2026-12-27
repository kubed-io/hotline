"""``kind: webhook`` (MAIL-39): POSTs the notification to the entry's ``url``.

Any ``2xx`` delivers it, and its body is never read. Nothing here logs, and no
failure's text holds the URL, its host or a token: a ``NotifyFailed`` names only the
status or the error's type. A redirect is never followed (BCK-14's reason: a custom
``auth.header`` would go to the new host).
"""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

import anyio
import httpx2
from pydantic import AfterValidator, Field

from ..backends.base import (
    AgentAuth,
    AgentUrl,
    NoCredential,
    _no_placeholder,
    auth_headers,
)
from ..domain import Notification
from .base import Notifier, NotifierConfig, NotifyFailed


class WebhookConfig(NotifierConfig):
    """A ``webhook`` entry of ``notifiers`` (CFG-19)."""

    kind: Literal["webhook"]
    url: Annotated[AgentUrl, AfterValidator(_no_placeholder)] = Field(
        description="Where the notification is POSTed: http or https, no userinfo "
        "and no {placeholder} (CFG-3). A credential goes in auth."
    )
    auth: AgentAuth = Field(default_factory=AgentAuth)
    timeout: float = Field(10, gt=0, description="Seconds the POST may take.")


class WebhookNotifier(Notifier[WebhookConfig]):
    """POSTs the notification as JSON, with the entry's auth, under its timeout."""

    kind: ClassVar[str] = "webhook"
    config = WebhookConfig

    def __init__(self, client: httpx2.AsyncClient) -> None:
        self._client = client

    async def notify(self, entry: WebhookConfig, notification: Notification) -> None:
        """Raises ``NotifyFailed``: ``answered <status>`` for anything but a ``2xx``,
        ``no credential`` for a token that can't be read (CFG-21), with no request
        sent, else the type of what stopped it (a timeout, DNS, a refused
        connection)."""
        body = notification.model_dump(mode="json")
        try:
            headers = auth_headers(entry.auth)
        except NoCredential:
            raise NotifyFailed("no credential") from None
        try:
            # httpx2's own timeouts don't apply on every transport: fail_after is
            # the limit, and httpx2 is given the same number for real sockets.
            with anyio.fail_after(entry.timeout):
                async with self._client.stream(
                    "POST",
                    entry.url,
                    json=body,
                    headers=headers,
                    timeout=entry.timeout,
                    follow_redirects=False,  # whatever the client says
                ) as response:
                    status = response.status_code
        except (TimeoutError, httpx2.HTTPError, httpx2.InvalidURL) as exc:
            # Only the type: an httpx2 error's text may quote the URL.
            raise NotifyFailed(type(exc).__name__) from None
        if not 200 <= status < 300:
            raise NotifyFailed(f"answered {status}")
