"""The Hotline-Agents selection grammar (MCP-23)."""

from __future__ import annotations

import time

import pytest

from kubed.hotline import config
from kubed.hotline.backends import base
from kubed.hotline.domain import (
    EVERY,
    InvalidRequest,
    InvalidSelection,
    Selection,
    accepts_of,
    selection,
)

SHAPE = "must be [alias=]name, [alias=]namespace/name or a glob, joined with ';'."
ALIASED = "can't give an alias to a glob or a ';' condition."
NO_ALIAS = "can't give an alias."


def test_no_value_is_every_agent():
    assert Selection.parse(None) == EVERY
    assert EVERY.items is None


def test_items_parse_into_conditions():
    parsed = Selection.parse("reviewer=selenium-flow/code-245, bar ,ns/*")
    assert parsed.items is not None
    assert [(i.position, i.alias, i.exact) for i in parsed.items] == [
        (1, "reviewer", "selenium-flow/code-245"),
        (2, None, "default/bar"),
        (3, None, None),
    ]
    assert parsed.items[1].text == "bar"


@pytest.mark.parametrize(
    ("selector", "address", "matches"),
    [
        ("*/cluster-*", "cluster/cluster-15", True),
        ("*/cluster-*", "actions/cluster-1", True),
        ("cluster/cluster-*", "actions/cluster-1", False),
        ("cluster-*", "default/cluster-x", True),
        ("cluster-*", "ops/cluster-x", False),
        ("cluster*", "default/cluster", True),
        ("*/reviewer", "kagent/reviewer", True),
        ("*", "default/a", True),
        ("*", "ops/a", False),
        ("*/*", "ops/a", True),
        ("ns/*", "ns/a", True),
    ],
)
def test_a_glob_matches_any_run_of_slug_characters(selector, address, matches):
    namespace, name = config.address(address)
    assert Selection.parse(selector).matches(namespace, name) is matches


def test_a_semicolon_is_and():
    chosen = Selection.parse("*/cluster-*;*/*-15")
    assert chosen.matches("cluster", "cluster-15")
    assert not chosen.matches("cluster", "cluster-1")
    assert not chosen.matches("ops", "x-15")


def test_a_comma_is_or():
    chosen = Selection.parse("ops/x, */cluster-*")
    assert chosen.matches("ops", "x")
    assert chosen.matches("a", "cluster-1")
    assert not chosen.matches("a", "b")
    assert EVERY.matches("any", "thing")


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
    ("glob", "name"),
    [
        (f"*/{'*' * 30}z", "reviewer-code-245"),
        (f"ops/*{'a*' * 30}b", "a" * 63),
        (f"*{'a*' * 30}b/x", "a" * 63),
    ],
)
def test_a_glob_never_backtracks_exponentially(glob, name):
    parsed = Selection.parse(glob)
    namespace = "a" * 63 if glob.startswith("*a") else "ops"
    started = time.perf_counter()
    assert parsed.matches(namespace, name) is False
    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize(
    "bad",
    [
        "Bad",
        "a/b/c",
        "=a",
        "a=",
        "a=b=c",
        "A=b",
        "Ab/c",
        "x;",
        "x;;y",
        "ops/**x*Y",
        f"{'a' * 65}*",
    ],
)
def test_a_bad_item_is_refused_naming_it(bad):
    with pytest.raises(InvalidSelection) as raised:
        Selection.parse("ok," + bad)
    assert str(raised.value) == f"Hotline-Agents item 2 '{bad}' {SHAPE}"


@pytest.mark.parametrize("item", ["label:team=party", "label:team", "*/x;label:k=v"])
def test_a_label_item_is_a_bad_item(item):
    with pytest.raises(InvalidSelection) as raised:
        Selection.parse(item)
    assert str(raised.value) == f"Hotline-Agents item 1 '{item}' {SHAPE}"


def test_a_name_part_ending_in_a_newline_is_refused():
    # ``$`` would let it through; the raw item is not quoted, as it is not safe to.
    with pytest.raises(InvalidSelection) as raised:
        Selection.parse("ops\n/x")
    assert str(raised.value) == f"Hotline-Agents item 1 {SHAPE}"


@pytest.mark.parametrize("item", ["r=ns/*", "r=*/x", "r=x;y"])
def test_an_alias_is_only_on_one_exact_address(item):
    with pytest.raises(InvalidSelection) as raised:
        Selection.parse(item)
    assert str(raised.value) == f"Hotline-Agents item 1 '{item}' {ALIASED}"


def test_a_bad_condition_beats_an_alias():
    with pytest.raises(InvalidSelection) as raised:
        Selection.parse("r=*;Bad")
    assert str(raised.value) == f"Hotline-Agents item 1 'r=*;Bad' {SHAPE}"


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


def test_no_accepts_is_every_caller():
    assert accepts_of(None) is EVERY


@pytest.mark.parametrize("bad", ["Bad", "a/b/c", "x;"])
def test_a_bad_accepts_item_is_named_by_position_only(bad):
    with pytest.raises(InvalidSelection) as refused:
        accepts_of("ok," + bad)
    assert str(refused.value) == f"accepts item 2 {SHAPE}"


def test_a_label_item_in_accepts_is_a_bad_item():
    with pytest.raises(InvalidSelection) as refused:
        accepts_of("ops/a, label:team=x")
    assert str(refused.value) == f"accepts item 2 {SHAPE}"
    assert "team" not in str(refused.value)


@pytest.mark.parametrize("text", ["", " ", " , "])
def test_accepts_names_no_agent(text):
    with pytest.raises(InvalidSelection) as refused:
        accepts_of(text)
    assert str(refused.value) == "accepts names no agent."


@pytest.mark.parametrize("text", ["r=ops/a", "r=x"])
def test_accepts_take_no_alias(text):
    with pytest.raises(InvalidSelection) as refused:
        accepts_of(text)
    assert str(refused.value) == f"accepts item 1 {NO_ALIAS}"
    assert NO_ALIAS == selection.NO_ALIAS


def test_an_over_long_accepts_is_refused():
    with pytest.raises(InvalidSelection) as refused:
        accepts_of("a," * 2049)
    assert str(refused.value) == "accepts is at most 4096 characters."
    assert accepts_of("a" * 64).items is not None


def test_the_accepts_cap_is_inclusive():
    at_the_cap = "a," * 2047 + "ab"
    assert len(at_the_cap) == 4096
    assert accepts_of(at_the_cap).items is not None
    with pytest.raises(InvalidSelection) as refused:
        accepts_of(at_the_cap + "c")
    assert str(refused.value) == "accepts is at most 4096 characters."


def test_the_header_texts_are_unchanged():
    with pytest.raises(InvalidSelection) as refused:
        Selection.parse("ok,Bad")
    assert str(refused.value) == f"Hotline-Agents item 2 'Bad' {SHAPE}"
    with pytest.raises(InvalidSelection) as blank:
        Selection.parse(" , ")
    assert str(blank.value) == "Hotline-Agents names no agent."


def test_accepts_are_parsed_once():
    assert accepts_of("ops/a") is accepts_of("ops/a")
