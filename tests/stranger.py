"""The outbound guard's fakes: a network and a resolver, so no test resolves a real
name or opens a socket (BCK-37)."""

from __future__ import annotations

import ssl
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Any

import httpcore2

from kubed.hotline.backends.outbound import StrangerClient

OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"


class FakeStream(httpcore2.AsyncMockStream):
    """A connection: it records the TLS it was asked for, what was written, and its close."""

    def __init__(self, response: bytes, tls_failure: str | None = None) -> None:
        super().__init__([response])
        self.tls_failure = tls_failure
        self.server_names: list[str | None] = []
        self.ssl_contexts: list[ssl.SSLContext] = []
        self.written = b""
        self.closed = False

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self.written += buffer

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> FakeStream:
        self.ssl_contexts.append(ssl_context)
        self.server_names.append(server_hostname)
        if self.tls_failure is not None:
            # As httpcore2 maps an ssl.SSLError: its text, the peer's name in it.
            raise httpcore2.ConnectError(self.tls_failure)
        return self

    async def aclose(self) -> None:
        self.closed = True
        await super().aclose()


class FakeNetwork(httpcore2.AsyncMockBackend):
    """Every dial, refused ones too; a dial to an IP in ``refuse`` fails as a real one
    does, naming the address, and a TLS handshake fails with ``tls_failure``'s text."""

    def __init__(
        self,
        response: bytes = OK,
        refuse: Iterable[str] = (),
        tls_failure: str | None = None,
    ) -> None:
        super().__init__([response])
        self.response = response
        self.refuse = set(refuse)
        self.tls_failure = tls_failure
        self.dialled: list[tuple[str, int]] = []
        self.streams: list[FakeStream] = []

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> FakeStream:
        self.dialled.append((host, port))
        if host in self.refuse:
            raise httpcore2.ConnectError(f"Connect call failed ('{host}', {port})")
        stream = FakeStream(self.response, self.tls_failure)
        self.streams.append(stream)
        return stream


class FakeResolver:
    """A name's next answer on each call, and the calls by name."""

    def __init__(self, answers: dict[str, list[list[str]]]) -> None:
        self.answers = {name: list(each) for name, each in answers.items()}
        self.calls: Counter[str] = Counter()

    async def __call__(self, host: str, port: int) -> Sequence[str]:
        self.calls[host] += 1
        return self.answers[host].pop(0)


def guard(
    answers: dict[str, list[list[str]]],
    response: bytes = OK,
    refuse: Iterable[str] = (),
    tls_failure: str | None = None,
) -> tuple[StrangerClient, FakeResolver, FakeNetwork]:
    resolver = FakeResolver(answers)
    network = FakeNetwork(response, refuse, tls_failure)
    return StrangerClient(resolve=resolver, network=network), resolver, network
