"""A caller's identity: its name, subject and client (AUTH-3, AUTH-4, STA-1), and the
slugs of a full address (MAIL-24)."""

from __future__ import annotations

import pytest

from kubed.hotline.domain.identity import (
    client_slug,
    identity_of,
    is_identity,
    parts,
    plain,
    subject_part,
    user_slug,
)

pytestmark = pytest.mark.unit

# The first 16 hex digits of SHA-256 of ``token:admin``, worked out once by hand.
ADMIN = "6a36bdbf412c0c4c"


def test_admin_and_a_jwt_named_admin_are_apart() -> None:
    token, jwt = subject_part("token", "admin"), subject_part("oidc", "admin")
    assert token != jwt
    for part in (token, jwt):
        assert len(part) == 16
        assert set(part) <= set("0123456789abcdef")


def test_the_admin_hash_is_fixed() -> None:
    assert subject_part("token", "admin") == ADMIN


def test_no_auth_has_no_subject_part() -> None:
    assert subject_part("anonymous", "anonymous") == ""
    assert subject_part(None, None) == ""


def test_client_slug() -> None:
    assert client_slug("my.app_x") == "my-app-x"
    assert client_slug(None) == "other"
    assert client_slug("claude") == "claude"
    assert client_slug("._") == "other"


def test_user_slug() -> None:
    assert user_slug("Dana Smith") == "dana-smith"
    assert user_slug("dana@example.com") == "dana-example-com"
    assert user_slug("李") is None
    assert user_slug("—") is None
    assert user_slug("a" * 70) == "a" * 63


def test_parts_round_trip() -> None:
    identity = identity_of("web/docs", ADMIN, "claude")
    assert identity == f"web/docs@{ADMIN}.claude"
    assert parts(identity) == ("web/docs", ADMIN, "claude")
    assert plain(identity) == "web/docs"
    assert is_identity(identity) is True
    assert parts(identity_of("docs", "", "claude")) == ("default/docs", "", "claude")
    assert is_identity("default/docs@.claude") is True
    assert parts("default/docs") == ("default/docs", None, None)
    assert plain("docs") == "default/docs"
    assert is_identity("default/docs") is False
    assert is_identity("docs@x") is False
    assert is_identity("default/docs@ABC.claude") is False
