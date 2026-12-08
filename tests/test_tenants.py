"""A tenant is a slug, and one function formats its keys (TNT-1, TNT-2, TNT-3)."""

from __future__ import annotations

import re

import pytest

from kubed.hotline.domain import DEFAULT_TENANT, InvalidRequest, tenant_key, tenant_slug
from kubed.hotline.domain.members import SLUG

pytestmark = pytest.mark.unit

GOOD = ["work", "a", "acme-2", "0", "a" * 64, "default"]
BAD = ["", "Work", "a:b", "a b", "-a", "a-", "a" * 65, "a/b", "a\n", "a_b"]


@pytest.mark.parametrize("value", GOOD)
def test_tenant_slug_accepts_slugs(value: str) -> None:
    assert tenant_slug(value) == value


@pytest.mark.parametrize("value", BAD)
def test_tenant_slug_refuses_the_rest(value: str) -> None:
    with pytest.raises(InvalidRequest) as refused:
        tenant_slug(value)
    text = str(refused.value)
    assert text == (
        "Hotline-Tenant must be a slug: lowercase letters, digits and hyphens, "
        "at most 64 characters."
    )
    assert value.strip() == "" or value not in text


def test_the_tenant_pattern_is_the_slug_pattern() -> None:
    for value in GOOD + BAD:
        valid = re.fullmatch(SLUG, value) is not None
        try:
            tenant_slug(value)
            accepted = True
        except InvalidRequest:
            accepted = False
        assert accepted == valid, value


def test_tenant_key_is_the_only_formatter() -> None:
    assert tenant_key("work", "task:x") == "t:work:task:x"
    assert tenant_key(DEFAULT_TENANT, "idx:members") == "t:default:idx:members"
    for bad in ["", "a:b", "A", "a" * 65]:
        with pytest.raises(ValueError):
            tenant_key(bad, "task:x")


def test_only_tenant_key_formats_a_tenant_segment() -> None:
    from pathlib import Path

    import kubed.hotline.domain.tenant as tenant_module

    root = Path(tenant_module.__file__).parents[2]
    own = Path(tenant_module.__file__).resolve()
    hits = [
        str(p)
        for p in root.rglob("*.py")
        if p.resolve() != own and "t:{" in p.read_text()
    ]
    assert hits == []


def test_over_stdio_the_tenant_is_the_processs_when_it_is_a_slug(monkeypatch) -> None:
    from kubed.hotline.caller import caller_of, tenant_of

    monkeypatch.delenv("HOTLINE_TENANT", raising=False)
    assert caller_of().tenant == tenant_of() == DEFAULT_TENANT
    monkeypatch.setenv("HOTLINE_TENANT", "work")
    assert caller_of().tenant == tenant_of() == "work"
    for bad in ("Work", "a:b", "", "  "):
        monkeypatch.setenv("HOTLINE_TENANT", bad)
        assert caller_of().tenant == DEFAULT_TENANT, bad


def test_a_request_never_reads_the_processs_tenant(monkeypatch) -> None:
    from kubed.hotline.caller import caller_of
    from tests.test_caller import _request

    monkeypatch.setenv("HOTLINE_TENANT", "work")
    assert caller_of(_request()).tenant == DEFAULT_TENANT
    assert caller_of(_request({"Hotline-Tenant": "acme"})).tenant == "acme"


def test_nothing_below_the_doors_reads_every_agent_but_the_registry() -> None:
    """The directory, the members and A2A ask ``agents_in(tenant)`` (TNT-5)."""
    from pathlib import Path

    import kubed.hotline.domain.tenant as tenant_module

    root = Path(tenant_module.__file__).parents[2]
    hits = [
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if p.name != "registry.py" and re.search(r"backends\.agents\b", p.read_text())
    ]
    assert hits == []
