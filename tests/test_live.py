"""The live models: a source, and a live agent's text as a stranger's (BCK-39)."""

from __future__ import annotations

import pytest
from pydantic import SecretStr, ValidationError

from kubed.hotline.backends.live import LiveAgent, LiveSource, LiveSources, entry_of

pytestmark = pytest.mark.unit


def agent(**fields: object) -> LiveAgent:
    return LiveAgent.model_validate({"name": "x", "backend": "llm", **fields})


def test_a_strangers_text_is_stripped_and_cut():
    assert agent(title="a\x07b" + "c" * 300).title == "ab" + "c" * 198
    assert agent(description="x\ny").description == "x y"
    assert len(agent(description="d" * 1500).description) == 1000


def test_skills_and_tags_are_cut():
    skill = {
        "id": "i" * 300,
        "name": "n" * 300,
        "description": "d" * 1500,
        "tags": {f"t{i}\x07" + "g" * 300 for i in range(25)},
    }
    kept = agent(skills=(dict(skill) for _ in range(25))).skills
    assert len(kept) == 20
    assert len(kept[0].tags) == 20
    assert all(tag.startswith("t") and len(tag) <= 200 for tag in kept[0].tags)
    assert not any("\x07" in tag for tag in kept[0].tags)
    assert len(kept[0].id) == 200
    assert len(kept[0].name) == 200
    assert len(kept[0].description) == 1000


def test_a_title_of_control_characters_is_none():
    assert agent(title="\x01\x02").title is None


def test_a_name_must_be_a_slug():
    with pytest.raises(ValidationError):
        agent(name="Not A Slug")
    with pytest.raises(ValidationError):
        agent(backend="a b")


def test_params_are_plain_text():
    with pytest.raises(ValidationError):
        agent(params={"host": SecretStr("x")})
    with pytest.raises(ValidationError) as bad:
        agent(params={"k\x07": "v"})
    assert "k\x07" not in str(bad.value)
    assert agent(params={"host": "env://HOME"}).params == {"host": "env://HOME"}


def test_sources_refuse_a_shared_name_or_namespace():
    with pytest.raises(ValueError, match="cat"):
        LiveSources(
            (
                LiveSource("cat", "cat-ns", None, ()),
                LiveSource("cat", "other", None, ()),
            )
        )
    with pytest.raises(ValueError, match="ns"):
        LiveSources((LiveSource("a", "ns", None, ()), LiveSource("b", "ns", None, ())))


def test_a_source_never_claims_default():
    with pytest.raises(ValueError):
        LiveSource("cat", "default", None, ())


def test_a_source_has_tenants_or_none():
    with pytest.raises(ValueError):
        LiveSource("cat", "cat", (), ())


def test_an_entry_takes_the_sources_namespace_and_tenants():
    entry = entry_of(
        LiveSource("cat", "cat", ("acme",), ()), LiveAgent(name="x", backend="llm")
    )
    assert entry.namespace == "cat"
    assert entry.tenants == ["acme"]
    assert entry.enabled
    assert entry.accepts is None
    assert entry.title == "x"
