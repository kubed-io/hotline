"""Sign-in for tests: the server token, and a real OIDC issuer.

The issuer publishes its key over loopback HTTP, because the verifier under test fetches
``jwks_uri`` itself: a mocked fetch would test the mock, and ``tests.served``'s client
override reaches only the backends. Taken from kubed-mcp's ``tests/jwks.py``, which it
doesn't ship. A test module imports ``issuer_fixture`` to take ``issuer``.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from fastmcp.server.auth.providers.jwt import RSAKeyPair
from joserfc.jwk import RSAKey

TOKEN = "s3cret-token"
KID = "test-key"
AUDIENCE = "https://hotline.example.com"


def bearer(value: str) -> dict[str, str]:
    """The ``Authorization`` header that sends ``value`` as the bearer."""
    return {"Authorization": f"Bearer {value}"}


class Issuer:
    """One issuer, signing with one key under ``KID``."""

    def __init__(self) -> None:
        self.keys = RSAKeyPair.generate()
        public = RSAKey.import_key(self.keys.public_key).as_dict(private=False)
        body = json.dumps(
            {"keys": [public | {"kid": KID, "use": "sig", "alg": "RS256"}]}
        ).encode()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # the stdlib's name
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        # A short poll, so close() doesn't wait out the stdlib's 0.5 s.
        threading.Thread(
            target=self.http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        ).start()
        port = self.http.server_address[1]
        self.issuer = f"http://127.0.0.1:{port}/realms/example"
        self.audience = AUDIENCE
        self.jwks_uri = f"{self.issuer}/protocol/openid-connect/certs"

    def oidc(self, **items: Any) -> dict[str, Any]:
        """The ``oidc`` section for this issuer, with ``items`` over it."""
        found = {"issuer": self.issuer, "audience": self.audience}
        return found | {"jwks_uri": self.jwks_uri} | items

    def mint(
        self,
        *,
        subject: str = "6b0f",
        claims: dict[str, Any] | None = None,
        **overrides: Any,
    ) -> str:
        """A JWT this issuer signs, with ``preferred_username: "alice"`` unless
        ``claims`` says otherwise; ``overrides`` go to ``RSAKeyPair.create_token``."""
        added = {"preferred_username": "alice"} | (claims or {})
        return self.keys.create_token(
            subject=subject,
            issuer=overrides.pop("issuer", self.issuer),
            audience=overrides.pop("audience", self.audience),
            expires_in_seconds=overrides.pop("expires_in_seconds", 300),
            additional_claims=added,
            kid=KID,
            **overrides,
        )

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture(name="issuer")
def issuer_fixture() -> Iterator[Issuer]:
    found = Issuer()
    yield found
    found.close()
