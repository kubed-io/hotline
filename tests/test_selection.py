"""The Hotline-Agents selection grammar (MCP-23)."""

from __future__ import annotations

import pytest

from kubed.hotline import config
from kubed.hotline.backends import base
from kubed.hotline.domain import (
    EVERY,
    InvalidRequest,
    InvalidSelection,
    Selection,
    selection,
)

SHAPE = "must be [alias=]name, [alias=]namespace/name or namespace/*."


def test_no_value_is_every_agent():
    assert Selection.parse(None) == EVERY
    assert EVERY.items is None


def test_items_parse():
    parsed = Selection.parse("reviewer=selenium-flow/code-245, bar ,ns/*")
    assert parsed.items is not None
    assert [(i.position, i.alias, i.selector) for i in parsed.items] == [
        (1, "reviewer", "selenium-flow/code-245"),
        (2, None, "bar"),
        (3, None, "ns/*"),
    ]
    assert parsed.items[1].text == "bar"


def test_empty_items_are_skipped():
    parsed = Selection.parse("a,,b,")
    assert parsed.items is not None
    assert [i.position for i in parsed.items] == [1, 2]


def test_no_item_is_refused():
    with pytest.raises(InvalidSelection) as raised:
        Selection.parse(" , ")
    assert str(raised.value) == "Hotline-Agents names no agent."
    assert isinstance(raised.value, InvalidRequest)


@pytest.mark.parametrize(
    "bad", ["Bad", "a/b/c", "=a", "a=", "*", "a=b=c", "A=b", "Ab/c"]
)
def test_a_bad_item_is_refused_naming_it(bad):
    with pytest.raises(InvalidSelection) as raised:
        Selection.parse("ok," + bad)
    assert str(raised.value) == f"Hotline-Agents item 2 '{bad}' {SHAPE}"


def test_an_alias_on_a_wildcard_is_refused():
    with pytest.raises(InvalidSelection) as raised:
        Selection.parse("r=ns/*")
    assert (
        str(raised.value)
        == "Hotline-Agents item 1 'r=ns/*' can't give an alias to namespace/*."
    )


@pytest.mark.parametrize("bad", ["a\x07", "a b", "a" * 10_000])
def test_an_unsafe_item_is_named_by_position_only(bad):
    with pytest.raises(InvalidSelection) as raised:
        Selection.parse(bad)
    assert str(raised.value) == f"Hotline-Agents item 1 {SHAPE}"


def test_the_slug_is_the_backends():
    assert f"^{selection.SLUG_PART}$" == base.SLUG


def test_the_selector_splits_with_address():
    assert config.address("ns/*") == ("ns", "*")
    assert config.address("a") == ("default", "a")
