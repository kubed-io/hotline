# The selection grammar Implementation Plan (#59)

> **History.** Built in #59, with the controller's rulings R1-R7 (below, under "Later"): the spec
> rows are MCP-23 to MCP-26, HTTP-2 and MBR-18, and the code is the truth. Do not execute this plan
> again. #59 (kubed-io/hotline#59) is the second sub-issue of Epic 6
> (#57), from the design talk of 2026-12-08
> (`wiki/superpowers/plans/2026-12-08-tenants-and-mesh-design.md`, §3.3): the `Hotline-Agents`
> selection grows name globs, `label:` items, `;` for AND and `,` or a repeat for OR, so a
> selection follows a session whose name changes and selects a group by label. Its requirements
> are MCP-23 and MCP-24 in the wiki spec and HTTP-2's `agents=` (branch `issue-59`, from the
> family branch `issue-57`). Accept lists (#61) and `a2a://` resources (Epic 7) are not built
> here.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://superpowers/subagent-driven-development/SKILL.md (recommended) or skill://superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `Hotline-Agents` and `?agents=` take globs (`*/cluster-*`), label items
(`label:team=party`, `label:team`), `;` for AND inside an item and `,` or a repeat for OR; the
selection is matched against the tenant's configured agents and its members; and `GET /agents`
takes the same selection.

**Architecture:**
- **One parser.** `domain/selection.py` turns the selection text into items of conditions and
  owns the refusal texts. Matching is pure: `SelectionItem.matches(namespace, name, labels)`,
  so #61's accept lists can match a caller with it.
- **One reader at the door.** `caller.selection_of(request)` reads every `Hotline-Agents` value,
  else every `?agents=` value, joins them with `,` (RFC 9110's rule for a repeat), and parses.
  `caller_of`, the carry and `GET /agents` all go through it.
- **One matcher in the hub.** `Directory.select` matches over the candidates (configured agents,
  then members, then the open names an exact item names) and every scoped read (`cards`, `card`,
  `require`, `unknown`) goes through it, so `list_agents`, the agents mode, `send_message`,
  `card://` and `GET /agents` agree.

**Tech Stack:** Python 3.11 floor; `kubed-mcp` 0.11 (through `kubed.mcp`); pydantic 2;
`urllib.parse.unquote_to_bytes` for the label escapes.

**Spec:** MCP-23, MCP-24, MCP-25 (`wiki/superpowers/specs/mcp-surface.md`), HTTP-2 (`http.md`),
MBR-18's label rules (`members.md`), MAIL-4's boxes (`mail.md`), TNT-4 (`tenants.md`). What this
plan adds is marked **Found** (read in the code, or probed) or **Decided** (a choice the rows left
open).

## Global Constraints

- **Worktree and branch.** `/projects/kubed-io/hotline-59`, branch `issue-59`, from `issue-57` at
  `e6e65ac` (#58 tenants and #60 `Hotline-Agent` merged). Its `wiki/` submodule is on its own
  branch `issue-59` at `93e060c`. Never `git add -A`, `git add .` or `commit -a`; stage exact
  paths. Never stash, never use `FETCH_HEAD`. Commits are signed.
- **Out of scope.** Accept lists (#61, MBR-23, TNT-12 to TNT-14, CFG-8's `accepts`), `a2a://`
  resources (Epic 7), MCP-28's `list_changed`, HTTP-2's `wake` filter. Leave their rows proposed.
- **Python and imports.** 3.11 floor. FastMCP and MCP names through `kubed.mcp`. No new module
  under `kubed/hotline`, so `[tool.setuptools].packages` is unchanged.
- **Front doors hold no rules.** The grammar is `domain/selection.py`; the reading is
  `caller.selection_of`; matching is `Directory.select`. No tool, route or middleware parses or
  matches a selection.
- **An address is split and joined only by `config.address`, `canonical` and `display`.**
- **A refusal quotes an item only through `SelectionItem.named()`** (quoted when safe, else
  `item N`), never a label's decoded value.
- **Public hygiene.** `example.com`, invented names (`alice`, `ops/x`, `cluster/cluster-15`,
  `team=party`), never a homelab hostname.
- **Generated files.** A changed route regenerates `generated/`
  (`uv run --no-sync python -m kubed.mcp.generate kubed.hotline.main:create_app --write`) and the
  wiki's pages (`uv run --no-sync python scripts/generate_wiki.py`) in the same task.
- **Tests never serve**; a test that joins members takes `engine` (through the `app` fixture),
  so it runs on memory and Redis.
- **The shared test Redis** is persistent and shared with other work: a test uses its own
  `hotline-test-<hex>` prefix through the `engine` or `own_prefix` fixture; never
  `FLUSHALL`/`FLUSHDB`, never a key it did not create.

**Setup and baseline (recorded 2026-12-08 at `e6e65ac`, before any change):**

```bash
cd /projects/kubed-io/hotline-59
uv venv && uv pip install -e '.[test]' && uv pip install pip   # .venv is ignored; no lock file
HOTLINE_TEST_REDIS_HOST=<the shared test Redis host> uv run --no-sync pytest -q -p no:cacheprovider
uv run --no-sync ruff check .
uv run --no-sync python scripts/generate_wiki.py --check
uv run --no-sync python -m kubed.mcp.generate kubed.hotline.main:create_app --check
npx --yes @redocly/cli@2 lint --config redocly.yaml generated/openapi.yaml
```

| Check | Baseline |
|---|---|
| pytest (the shared test Redis, both engines) | `2824 passed, 20 skipped in 217.18s` (2844 tests) |
| ruff | `All checks passed!` |
| `generate_wiki.py --check` | exit 0 |
| `kubed.mcp.generate ... --check` | exit 0 |
| Redocly lint | valid |

**Every task ends with** ruff; the full pytest line above (the count only grows, less the tests a
task names as replaced); both generate checks; and the Redocly lint when Task 4 changed a route.

## Found

1. **The grammar is MCP-23's built half.** `Selection.parse` (`domain/selection.py:53`) takes
   `[alias=]name`, `[alias=]namespace/name` and `namespace/*`, one regex per item. Probed:
   `*/cluster-*`, `cluster/cluster-*`, `label:team=party`, `label:team` and
   `*/cluster-*;label:team=party` are each refused with `Hotline-Agents item 1 … must be
   [alias=]name, [alias=]namespace/name or namespace/*.`; the label ones by position only, as `:`
   is not in `_QUOTABLE`. A bare `*` is refused.
2. **A repeat is dropped.** `_read` (`caller.py:95`) takes `found[0]`, though kubed-mcp's
   `request_values` gives every value. Probed: two `Hotline-Agents` headers select only the first;
   `?agents=ops/a&agents=ops/b` only `ops/a`. A header beats the query whole (`ops/a` header with
   `?agents=ops/b` is `ops/a`). Starlette decodes the query once, so `?agents=ops/a%2Cops/b` is
   two items. The carry (`carried`, `caller.py:289`) writes the first value only.
3. **A selection with items reaches configured agents only.** `Directory.select`
   (`hub/directory.py:119`) iterates `agents_in(tenant)`; `cards(scope=…)` with items adds no
   member; `card(scope=…)` looks at `cards(members=False)`. Probed with members `ops/x` and
   `cluster/cluster-15` joined: `ops/*`, `cluster/cluster-15` and an open-namespace
   `open/future` each select nothing. `test_a_scope_with_items_reaches_configured_agents_only`
   pins this. With no selection, `list_agents` shows the members but the agents mode lists only
   the configured agents (probed: `assistant`, `reviewer`).
4. **Outside the selection is a ghost already.** Probed under `Hotline-Agents: assistant`:
   `send_message` to member `ops/x` and to `ops/ghost` both answer `Unknown agent '<to>'.
   Available agents in this session's Hotline-Agents selection: assistant. Call list_agents to
   inspect.` (`Directory.unknown`, which lists `cards(members=False)` online).
5. **An answer passes the selection.** `Hub.accept` (`hub.py:346`) tries `_answered` when
   `require` raises `UnknownAgent`. Probed: `ops/bob` mails `cluster/cluster-15`, which answers
   `to=ops/bob` under `Hotline-Agents: assistant`; the task is `completed`.
6. **`GET /agents` ignores `agents=`.** Probed: `?agents=assistant`, `?agents=label:team=party`
   and `?agents=Bad` all return every agent with `200`. Its `label=KEY=VALUE` filter
   (`http/routes.py:71`) is `cards(labels=…)`, which ANDs every pair.
7. **Labels exist only on members** (`MemberRecord.labels`, shown on the member card); a
   configured agent's card has `labels: {}` (DOM-1). MBR-18's rules are
   `domain/members.py`'s `LABEL_KEY` and `MAX_LABEL_VALUE`.
8. **Where the selection is read.** `caller_of` (`Caller.agents`), `carried`; used by
   `HotlineVisibility` (`on_list_tools`, `on_call_tool`, `on_read_resource` for `task://`,
   `_rewrite`), `via_of` and `list_agents` (`mcp/tools.py`), `Hub.accept`/`send` (`scope=`), and
   `card://` (`mcp/resources.py:40`). A2A never reads it.
9. **Sizing.** With a prototype that puts members into `select` for every selection (no selection
   included) and lets `card`/`unknown` see them, one existing test fails on the memory engine:
   `test_members_directory.py::test_a_scope_with_items_reaches_configured_agents_only`.
   `test_tenants.py:671` builds a `SelectionItem(selector=…)` by hand and must follow the new
   model.

## Decided

1. **The selection text.** It is the header's values, else the query's values (decoded once by
   Starlette, as every URL library expects), joined with `,`. A blank text is no selection
   (every agent). Items are split on `,`, conditions on `;`, each stripped; an empty item is
   skipped (as now, numbered by position after the skip), an empty condition (`a;`, `a;;b`) makes
   the item bad.
2. **A name condition** is `name` or `namespace/name`, each part a slug or a glob part: 1 to 64
   of `[a-z0-9-]` and `*`, with at least one `*`. `*` matches any run of `[a-z0-9-]`, empty
   included. A bare name or glob is in `default` (MAIL-2), so `*` is `default/*` and `*/*` is
   every agent. `namespace/*` is the glob it always was. A name condition is never
   percent-decoded.
3. **A label condition** is `label:KEY` or `label:KEY=VALUE`, split on the first `=`. Key and
   value are each percent-decoded as UTF-8 (`unquote_to_bytes(…).decode("utf-8")`); a `%` not
   followed by two hex digits, or bytes that aren't UTF-8, make the item bad. The decoded key must
   match `LABEL_KEY` and the value hold at most `MAX_LABEL_VALUE` characters and no control
   character (MBR-18), else the item is bad. `label:KEY=` matches the empty value. In a URL a
   literal comma in a value is `%252C` when written by hand; `urlencode` writes it from the text
   `label:k=a%2Cb`.
4. **An alias** is `<slug>=` at the start of an item that doesn't start with `label:`. Every
   condition is parsed first (a bad one is the shape refusal); then an alias on anything but one
   exact name condition is the alias refusal.
5. **The texts**, in `domain/selection.py`:
   - `SHAPE = "must be [alias=]name, [alias=]namespace/name, a glob or label:KEY[=VALUE],
     joined with ';'."`
   - `ALIASED = "can't give an alias to a glob, a label or a ';' condition."`
   - `_QUOTABLE` gains `:`, `;` and `%`: `^[A-Za-z0-9_./*=:;%-]{1,200}$`.
   - `names no agent`, `names '…' again as '…'` and `gives the tool name` keep their texts.
6. **The model.** `NameCondition(namespace, name)`, `LabelCondition(key, value: str | None)`,
   `SelectionItem(position, text, alias, conditions)`; `SelectionItem.exact -> str | None` (the
   canonical address of an item that is one name condition with no `*`);
   `SelectionItem.matches(namespace, name, labels) -> bool` (every condition);
   `Selection.matches(namespace, name, labels) -> bool` (any item; `EVERY` matches all).
   `selector` goes.
7. **The candidates** of `Directory.select(tenant, scope)`: the configured agents of the tenant
   in config order, then the members newest first (a member under a configured agent's address
   hidden, as `cards` does), whatever their status; with items, then the open card of each
   `exact` address that is neither and that `Members.would_box` gives a box (MAIL-4), in item
   order. A glob or label never selects an open name nobody holds. With no selection, every
   configured agent and every member: the agents mode then lists members too (Question 1).
8. **Tool names.** As MCP-25 and today: the alias, else the name; non-aliased selected agents
   sharing a name are each `<namespace>__<name>` (left out and logged past 64). The clash refusal
   (`gives the tool name 'x', which item M … gives too`) is kept for two **exact** items. A tool
   name given by a glob or label item that clashes with any other tool is renamed
   `<namespace>__<name>` instead, so a member joining never breaks a selection (Question 2).
9. **The scoped reads.** `cards(scope=…)` with items is the selected cards (members included);
   `members=False` keeps the configured agents only, whatever the scope. `card(…, scope=…)` with
   items finds the address among the selected cards, else `unknown`. `unknown` lists, under a
   selection, the selected online agents, members included; with none, the online configured
   agents as now (Question 4).
10. **`GET /agents`** reads `selection_of(request)` (the `Hotline-Agents` header, then
    `?agents=`, as MCP-1); a bad selection, or two exact items that clash, is `400`
    `{"error": "invalid_request", "detail": <MCP-23's text>}`. `label=KEY=VALUE` stays an AND
    filter over the selection's result; `namespace` and `status` too.
11. **Answers stay as they are** (Found 5): an answer to an agent outside the selection lands.
    It is pinned, not changed.
12. **A member's tool names no skill.** `agent_tools.describe` skips a member's `mail` skill as
    it skips `default`, so a member's tool reads `A live <harness> session. Sends a message to
    <address> through Hotline; …` (MCP-26).

## File Structure

| File | Change |
|---|---|
| `kubed/hotline/domain/selection.py` | the grammar, the conditions, `matches`, the texts |
| `kubed/hotline/domain/__init__.py` | exports `NameCondition`, `LabelCondition` |
| `kubed/hotline/caller.py` | `_read_all`, `selection_of`; `caller_of` and `carried` use it |
| `kubed/hotline/hub/directory.py` | candidates, `select` over them, the scoped reads |
| `kubed/hotline/http/routes.py` | `AGENTS`, `AGENTS_QUERY` params; `agents` reads the selection |
| `generated/openapi.yaml`, the wiki's `Endpoints` page | regenerated (Task 4) |
| `tests/test_selection.py` | the grammar (Task 1) |
| `tests/test_caller.py` | the reader and the carry (Task 2) |
| `tests/test_directory.py`, `test_members_directory.py`, `test_tenants.py` | matching (1, 3, 4) |
| `tests/test_selection_e2e.py` | **New.** The selection through MCP (Task 5) |
| wiki specs, `wiki/Clients.md`, `AGENTS.md`, `CHANGELOG.md` | Task 6 |

## Review Focus

1. **A member joining never breaks a selection.** A glob or label that newly matches a member
   whose name equals an alias or another tool gets `<namespace>__<name>`; only two exact items
   in the header are refused. A selection that worked keeps working on the next `tools/call`.
2. **A ghost and an agent outside the selection read the same**, on `send_message`, an agent
   tool in the agents mode and `card://`: the text differs only in the quoted `to`.
3. **The escapes.** In a header `label:k=a%2Cb` is one item whose value is `a,b`; in a URL the
   same text is `label:k=a%252Cb`; `%zz`, `%E9` alone and a decoded control character are the
   shape refusal, quoting the item only when it is safe; a name condition is never decoded.
4. **Repeats are OR everywhere they travel:** two headers, two query parameters, a proxy's
   comma-joined line, and a path A worker's carry all select the same agents; a header still
   beats the query whole.
5. **A member is selected whatever its presence** (left, lapsed while its record lives, busy),
   and an open name only by an exact item; a label never matches a configured agent.

---

### Task 1: The grammar (MCP-23)

**Files:** `kubed/hotline/domain/selection.py`, `kubed/hotline/domain/__init__.py`,
`kubed/hotline/hub/directory.py` (matching only), `tests/test_selection.py`,
`tests/test_directory.py`, `tests/test_tenants.py:671`.

**Interfaces:**
- Produces: `NameCondition(namespace: str, name: str)`, `LabelCondition(key: str, value: str |
  None)`, both frozen; `SelectionItem(position: int, text: str, alias: str | None, conditions:
  tuple[NameCondition | LabelCondition, ...])` with `exact: str | None` (property),
  `matches(namespace: str, name: str, labels: Mapping[str, str]) -> bool` and `named() -> str`;
  `Selection.parse(value: str | None) -> Selection` and `Selection.matches(namespace, name,
  labels) -> bool`; constants `SHAPE`, `ALIASED`.

- [ ] **Write failing tests** in `tests/test_selection.py` (`SHAPE` and `ALIASED` from Decided 5;
  the old `SHAPE` constant and `test_items_parse`'s `selector` tuple go):
  - `test_items_parse_into_conditions`: `"reviewer=selenium-flow/code-245, bar ,ns/*"` gives
    positions 1-3, alias `reviewer` on item 1, `exact` `selenium-flow/code-245`,
    `default/bar`, None.
  - `test_a_glob_matches_any_run_of_slug_characters`, parametrised over (selector, address,
    matches): `("*/cluster-*", "cluster/cluster-15", True)`, `("*/cluster-*",
    "actions/cluster-1", True)`, `("cluster/cluster-*", "actions/cluster-1", False)`,
    `("cluster-*", "default/cluster-x", True)`, `("cluster-*", "ops/cluster-x", False)`,
    `("cluster*", "default/cluster", True)`, `("*/reviewer", "kagent/reviewer", True)`,
    `("*", "default/a", True)`, `("*", "ops/a", False)`, `("*/*", "ops/a", True)`,
    `("ns/*", "ns/a", True)`.
  - `test_a_label_item_matches_a_value_or_a_key`: `label:team=party` matches
    `{"team": "party"}`, not `{"team": "ops"}` or `{}`; `label:team` matches both and not `{}`;
    `label:team=` matches `{"team": ""}` only.
  - `test_a_semicolon_is_and`: `*/cluster-*;label:team=party` matches `cluster/c1` with
    `team=party`, not `cluster/c1` with `team=ops`, not `ops/x` with `team=party`.
  - `test_a_comma_is_or`: `Selection.parse("ops/x, label:team=party").matches` is True for
    `ops/x` with no labels and for `a/b` with `team=party`; `EVERY.matches` is True for anything.
  - `test_a_label_is_percent_decoded`: `label:topic=a%2Cb` matches `{"topic": "a,b"}`;
    `label:k=a%3Bb` matches `{"k": "a;b"}`; `label:k=a%25b` matches `{"k": "a%b"}`;
    `label:k=a+b` matches `{"k": "a+b"}`; `label:example.com%2Fteam=x` matches
    `{"example.com/team": "x"}`; `label:k=a=b` matches `{"k": "a=b"}`.
  - `test_a_bad_item_is_refused_naming_it`, parametrised over `Bad`, `a/b/c`, `=a`, `a=`,
    `a=b=c`, `A=b`, `Ab/c`, `label:`, `label:=x`, `label:-k`, `label:k=%zz`, `label:k=%E9`,
    `label:k=%07`, `label:k=%`, `x;`, `x;;y`, `ops/**x*Y`, `f"{'a' * 65}*"`:
    `Selection.parse("ok," + bad)` raises `InvalidSelection` whose text is
    `f"Hotline-Agents item 2 '{bad}' {SHAPE}"`.
  - `test_an_over_long_label_value_is_refused`: `"label:k=" + "v" * 257` is
    `f"Hotline-Agents item 1 {SHAPE}"` (over 200 characters, so unquoted).
  - `test_an_alias_is_only_on_one_exact_address`, parametrised over `r=ns/*`, `r=*/x`,
    `r=label:k`, `r=label:k=v`, `r=x;label:k`, `r=x;y`: text
    `f"Hotline-Agents item 1 '{item}' {ALIASED}"`.
  - `test_a_bad_condition_beats_an_alias`: `r=*;Bad` is the `SHAPE` text.
  - `test_an_unsafe_item_is_named_by_position_only`: keep, over `a\x07`, `a b`, `"a" * 10_000`,
    `label:k=a b`.
  - Update `test_a_bad_item_is_refused_naming_it`'s old list (drop `*`, now `default/*`) and
    `test_an_alias_on_a_wildcard_is_refused` (the `ALIASED` text).
  - `tests/test_directory.py::test_globs_and_labels_select_configured_agents`: configured
    `x/a`, `x/ab`, `y/a`; `*/a` selects `x__a`, `y__a`; `x/a*` selects `a`, `ab`;
    `label:team` selects nothing.
- [ ] **Run them:** `uv run --no-sync pytest -q tests/test_selection.py tests/test_directory.py`.
  Expected: FAIL (no `conditions`, globs and labels refused).
- [ ] **Implement** Decided 1-6 in `domain/selection.py`. A glob part compiles to
  `re.fullmatch` with each `*` as `[a-z0-9-]*` and the rest `re.escape`d; label decoding is one
  helper `_decoded(text: str) -> str` that raises `ValueError` on a bad escape or non-UTF-8.
  In `Directory.select`, replace `address(item.selector)` matching with
  `item.matches(entry.namespace, entry.name, {})`; aliases still come from `item.alias`.
  `test_tenants.py:671` builds its item with `Selection.parse("wk")`.
- [ ] **Run the task's checks.** Commit: `feat(selection): globs, label items and ';' for AND
  (#59)`.

### Task 2: One reader at the door, repeats are OR (MCP-1, MCP-23)

**Files:** `kubed/hotline/caller.py`, `tests/test_caller.py`.

**Interfaces:**
- Consumes: `Selection.parse` (Task 1).
- Produces: `caller._read_all(query, headers, names: tuple[str, str]) -> str | None` (every
  header value, else every query value, each stripped, blanks dropped, joined with `,`; None when
  nothing is left); `caller.selection_of(request: Request | None = None) -> Selection` (the
  request's selection; on a worker the carried one; off HTTP `EVERY`; raises `InvalidSelection`).
  `caller_of` builds `Caller.agents` with it; `carried()[CARRIED_AGENTS]` is the joined text.

- [ ] **Write failing tests** in `tests/test_caller.py` (`_request` takes `headers` as a list of
  pairs where a test repeats one):
  - `test_repeated_selection_headers_are_or`: two `Hotline-Agents` headers `ops/a` and `ops/b`
    give items `ops/a`, `ops/b` (positions 1, 2), through `caller_of` and `selection_of`.
  - `test_repeated_selection_params_are_or`: `?agents=ops/a&agents=ops/b,ops/c` gives three items.
  - `test_a_merged_header_is_the_same_selection`: `Hotline-Agents: ops/a, ops/b` equals the two
    headers' selection.
  - `test_the_header_still_beats_the_query`: header `ops/a` with `?agents=ops/b` is `ops/a`.
  - `test_a_query_comma_may_be_encoded`: `?agents=ops/a%2Cops/b` is two items, and
    `?agents=label:k=a%252Cb` is one label item matching `{"k": "a,b"}`.
  - `test_blank_repeats_are_no_selection`: two blank headers, and `?agents=&agents=`, are
    `EVERY`.
  - `test_the_carry_keeps_every_repeat`: `carried(...)[CARRIED_AGENTS]` for the two headers is
    `"ops/a,ops/b"`, and a worker reading it selects both (as
    `test_a_worker_reads_the_carried_agent` reads a carry).
  - `test_selection_of_reads_nothing_else`: with `Hotline-Tools: bad` and `Hotline-Agent: a/b/c`,
    `selection_of` returns the selection and refuses nothing.
- [ ] **Run them:** `uv run --no-sync pytest -q tests/test_caller.py -k "selection or repeat or
  carry or merged or beats or encoded"`. Expected: FAIL (one item; no `selection_of`).
- [ ] **Implement** `_read_all` and `selection_of`; `caller_of` and `carried` use them for
  `AGENTS` only (the other headers keep `_read`).
- [ ] **Run the task's checks.** Commit: `feat(caller): repeated Hotline-Agents values are OR
  (#59)`.

### Task 3: The selection reaches members (MCP-23, MCP-24, MCP-25)

**Files:** `kubed/hotline/hub/directory.py`, `kubed/hotline/mcp/agent_tools.py`,
`tests/test_members_directory.py`, `tests/test_directory.py`, `tests/test_agent_tools.py`.

**Interfaces:**
- Consumes: `SelectionItem.matches`, `SelectionItem.exact` (Task 1).
- Produces: `Directory._candidates(tenant: str, scope: Selection) -> list[AgentCard]`
  (Decided 7); `select(tenant, scope) -> list[AgentTool]` over them (Decided 8);
  `cards`, `card`, `require`, `unknown` as Decided 9. Signatures are unchanged.

- [ ] **Write failing tests** in `tests/test_members_directory.py` (members joined with `join`,
  labels given per test; `tools(…)` as in `test_directory.py`):
  - `test_a_glob_selects_members_after_the_configured_agents`: join `cluster/cluster-15`, then
    `cluster/cluster-16`, then `ops/x`; `*/cluster-*` gives `cluster-16`, `cluster-15`
    (newest first); `assistant, */cluster-*` gives `assistant` first.
  - `test_a_label_item_selects_members`: `team=party` on `cluster/cluster-15` and `ops/x`,
    `team=ops` on `ops/y`: `label:team=party` gives the two; `label:team` the three;
    `*/cluster-*;label:team=party` only `cluster-15`.
  - `test_a_member_is_selected_whatever_its_presence`: a member that left (record living) is
    selected with status `offline`; `cards(scope)` default `online` hides it, `status="all"`
    shows it; `require(…, scope)` returns its card (it takes mail).
  - `test_an_exact_item_selects_an_open_name`: with namespace `open` `mailbox: open`,
    `open/future` selects the open card (`kind == "member"`, `offline`); `open/*` and
    `label:team` select nothing of it; `require("open/future", scope)` returns it.
  - `test_with_no_selection_every_member_is_a_tool`: `select(EVERY)` is the configured agents,
    then the members.
  - `test_a_glob_clash_renames_the_member_not_refuses`: configured `default/assistant`; member
    `ops/x`; `x=assistant, ops/*` gives `x` → `default/assistant` and `ops__x` → `ops/x`; the
    same with `label:team=party` matching `ops/x`.
  - `test_two_exact_items_that_clash_are_still_refused`: `x=assistant, ops/x` (member `ops/x`)
    is `Hotline-Agents item 2 'ops/x' gives the tool name 'x', which item 1 'x=assistant' gives
    too.`
  - `test_an_agent_outside_the_selection_reads_as_a_ghost`: under `*/cluster-*`,
    `require("ops/x")` and `require("ops/ghost")` texts are equal once `ops/x`/`ops/ghost` are
    swapped; each lists `cluster/cluster-15` (the selected online member).
  - `test_a_selection_is_per_tenant_for_members`: a member of `work` matches `*/*` in `work`
    only.
  - Replace `test_a_scope_with_items_reaches_configured_agents_only` with
    `test_a_scope_with_items_reaches_members` (`ops/*` gives `ops/x` from `cards`, `select` and
    `card`).
  - `test_directory.py::test_members_false_keeps_configured_agents_under_a_selection`:
    `cards(…, scope=Selection.parse("*/*"), members=False)` holds no `kind == "member"`.
  - `test_agent_tools.py::test_a_members_tool_names_no_skill`: `describe(member_card)` has no
    `Skills:` line and ends with the `Sends a message to ops/x through Hotline…` sentence.
- [ ] **Run them:** `uv run --no-sync pytest -q tests/test_members_directory.py
  tests/test_directory.py`. Expected: FAIL (members never selected).
- [ ] **Implement** Decided 7-9 and 12. `select` indexes the candidates where it indexed entries; a
  configured card is still built by `_card`, a member's by `member_card`, an open name's by
  `open_card`; the giver of a non-aliased tool is its first matching item, and a clash renames
  unless both givers have `exact`.
- [ ] **Run the task's checks.** Commit: `feat(directory): the selection reaches members (#59)`.

### Task 4: `GET /agents` takes the selection (HTTP-2)

**Files:** `kubed/hotline/http/routes.py`, `generated/`, the wiki's generated pages,
`tests/test_members_directory.py`.

**Interfaces:**
- Consumes: `caller.selection_of` (Task 2), `Directory.cards(scope=…)` (Task 3).
- Produces: `routes.AGENTS = Param("Hotline-Agents", in_="header", …)`,
  `routes.AGENTS_QUERY = Param("agents", in_="query", …)`.

- [ ] **Write failing tests** in `tests/test_members_directory.py` (with the `client` fixture):
  - `test_get_agents_takes_a_selection`: `?agents=*/cluster-*` lists the cluster members only;
    `?agents=label:team=party` the labelled ones.
  - `test_get_agents_repeats_are_or`: `?agents=assistant&agents=ops/x` lists both.
  - `test_get_agents_reads_the_header_first`: `Hotline-Agents: ops/x` with `?agents=assistant`
    lists `ops/x` only.
  - `test_get_agents_ands_label_with_the_selection`: `?agents=*/*&label=team=party` lists only
    `team=party` members; `namespace` and `status` filter the selection too.
  - `test_get_agents_decodes_a_label_value`: a member labelled `topic=a,b`;
    `?agents=label:topic=a%252Cb` and `Hotline-Agents: label:topic=a%2Cb` list it.
  - `test_a_bad_selection_is_a_400_with_mcp_23s_text`: `?agents=Bad` is `400` with
    `detail == "Hotline-Agents item 1 'Bad' " + SHAPE`; `?agents=x=assistant,ops/x` (member
    `ops/x`) is `400` with the tool-name text; `?agents=label:k=%25zz` (the text `label:k=%zz`)
    is `400`.
  - `test_get_agents_selection_is_the_tenants`: with `?tenant=work`, `*/*` lists only `work`'s
    members and the configured agents in it.
- [ ] **Run them:** `uv run --no-sync pytest -q tests/test_members_directory.py -k get_agents`.
  Expected: FAIL (`agents=` ignored, `200`).
- [ ] **Implement** Decided 10: the params' descriptions are `"A selection in MCP-23's grammar:
  [alias=]address, globs and label:KEY[=VALUE] items, ';' for AND, ',' or a repeat for OR."`
  and, for the query, `"The selection, where a header can't be sent."`; the 400's `errors=`
  text becomes `"A filter's value, the selection or the tenant isn't one this route takes."`.
- [ ] **Regenerate** `generated/` and the wiki pages.
- [ ] **Run the task's checks, including the Redocly lint.** Commit: `feat(http): GET /agents
  takes the selection (#59)`.

### Task 5: The selection through MCP, end to end

**Files:** `tests/test_selection_e2e.py` (new). The tests should pass already; one that fails is
fixed in Task 1-4's files, never papered over here.

Each test takes `engine`, builds the app as `tests/test_member_send.py` does (`state`,
`Members.register` with labels), and talks through `over_http` (`tests/test_agent_tools.py`),
with `url="http://test/mcp?agents=…"` where a test repeats the parameter.

- [ ] **Write the tests:**
  - `test_the_agents_mode_lists_a_tool_per_selected_member`: `Hotline-Tools: agents`,
    `Hotline-Agents: */cluster-*,label:team=party`; `tools/list` is the members' tools (newest
    first), then `get_task`.
  - `test_the_agents_mode_with_no_selection_lists_members`: configured tools, then members'.
  - `test_list_agents_is_the_selection`: directory mode, `status: all`, under
    `?agents=assistant&agents=label:team=party`.
  - `test_a_member_tool_sends_mail`: calling `cluster-15` sends mail to `cluster/cluster-15`; the
    member's `check_inbox` takes it.
  - `test_a_send_outside_the_selection_is_a_ghost`: `send_message` to `ops/x` (unselected
    member) and to `ops/ghost` are tool errors whose texts are equal with the name swapped; in
    the agents mode a call of tool `x` reads the same as tool `ghost`.
  - `test_a_card_outside_the_selection_is_unknown`: `card://ops/x` under `*/cluster-*` reads as
    `card://ops/ghost` does; `card://cluster/cluster-15` reads.
  - `test_a_bad_item_is_invalid_params_on_every_request`: `Hotline-Agents: label:k=%zz` on
    `tools/list`, `tools/call` (`list_agents`) and a `task://` read: each `-32602` with
    `"Hotline-Agents item 1 'label:k=%zz' " + SHAPE`.
  - `test_path_a_keeps_a_repeated_selection`: a tasks client (`call_tool_task`, as
    `test_member_send.py` sends mail on path A) in the agents mode with
    `?agents=assistant&agents=*/cluster-*` calls tool `cluster-15`. The worker, which reads the
    selection from the carry, sends the mail (the member's `check_inbox` takes it); with only the
    first repeat carried it would be `Unknown agent`.
  - `test_an_answer_outside_the_selection_lands`: `ops/bob` (member) mails `cluster/cluster-15`;
    the cluster member's connection with `Hotline-Agents: assistant` sends `to=ops/bob`; bob's
    task is `completed` (Found 5).
  - `test_a_selection_follows_a_new_name`: `*/cluster-*` lists `cluster-15`; after it leaves and
    `cluster/cluster-16` joins, the next `tools/list` lists `cluster-16` and keeps the left one
    while its record lives.
- [ ] **Run the task's checks.** Commit: `test(selection): the selection through MCP, end to end
  (#59)`.

### Task 6: The spec, AGENTS.md and CHANGELOG

- [ ] **The wiki, on its `issue-59` branch:**
  - `mcp-surface.md`: the story at line 25 loses *(proposed)*. MCP-23: the members sentence, the
    tenant clause, the glob and label bullets, the `;`/repeat paragraph and the two new texts
    lose *(proposed)*; the two old texts they replace go. Add Decided 1-3's rules in a sentence
    each (a bare glob is in `default`; `*` is any run; a name is never decoded; a label key and
    value follow MBR-18), Decided 7's "a glob or a label never selects an open name nobody
    holds", and Decided 8's clash rule in place of "two items that give one tool name are
    refused" (only two exact items are refused; a glob's or label's agent is renamed
    `<namespace>__<name>`). MCP-25 notes the member case of the shared-name rule; MCP-26's
    "the default skill doesn't count" adds "nor a member's `mail` skill".
  - `http.md` HTTP-2: `agents=` loses *(proposed)* and reads "the selection, from
    `Hotline-Agents` or `agents=` (MCP-1's order), in MCP-23's grammar; a bad one is `400` with
    MCP-23's text"; `wake` stays proposed.
  - `members.md` MBR-18: "`GET /agents` filters on them (HTTP-2), and a selection's `label:`
    items match them (MCP-23)."
  - `wiki/Clients.md`: the `Hotline-Agents` bullet gains one example,
    `Hotline-Agents: */cluster-*;label:team=party`.
  - Regenerate the pages, check them, commit the wiki and push its branch first.
- [ ] **`AGENTS.md`**, under **Learned invariants**: "**The selection is read once and matched
  once.** `caller.selection_of` is the one reader of `Hotline-Agents`/`?agents=` (every repeat,
  joined with `,`; the carry keeps the joined text); `domain/selection.py` is the one grammar and
  owns its texts; `Directory.select` is the one matcher, over the configured agents, the members
  and the open names an exact item names. A glob or label clash renames, never refuses."
- [ ] **`CHANGELOG.md`** `[Unreleased]` under `### Added`: "`Hotline-Agents` takes globs
  (`*/cluster-*`), `label:KEY[=VALUE]` items and `;` for AND, and selects members as well as
  configured agents; a repeated header or parameter adds items."; "`GET /agents` takes
  `agents=` (or `Hotline-Agents`)."; under `### Changed`: "With no selection, the `agents`
  mode lists a tool for each member too."
- [ ] **Run the task's checks.** Commit the repo's changes and the wiki pointer: `docs: the
  selection grammar (#59)`.

---

## Self-review

- **Rows covered.** MCP-23's grammar (Task 1), its reading and repeats (2), its members and open
  names (3), its refusals (1, 3, 5); MCP-24's view and ghost text (3, 5); MCP-25's naming with
  members (3); HTTP-2's `agents=` (4); MCP-1's `Hotline-Agents` row and the carry (2, 5).
- **Left for others.** Accept lists and MCP-30 (#61); `a2a://` (Epic 7); MCP-28 (proposed).
- **Type consistency.** `SelectionItem.matches(namespace, name, labels)` and
  `Selection.matches(...)` in Tasks 1, 3; `selection_of(request) -> Selection` in Tasks 2, 4;
  `select`, `cards`, `card`, `require`, `unknown` keep their signatures.
- **Proportion.** Six tasks; Task 3 is the only one that reshapes code, and Found 9 sizes its
  fallout at one test.

## Later

Left open on purpose after the build:

- **Roster reads per request, no cache.** `select` reads the tenant's roster on every scoped
  call, and `_rewrite` reads the member roster on every non-registered tool call in every mode.
  A per-request memo is the follow-up if the roster grows.
- **Rulings that overrode this plan.** With no selection the `agents` mode lists configured
  agents only, and any item, `*/*` included, reaches members (R1). A glob or label clash renames
  to `<namespace>__<name>`; two exact items that clash are refused (R2). The ghost text under a
  selection lists the selected online members (R4). `GET /agents` reads the header, then
  `agents=` (R7).
- Accept lists and MCP-30 (#61), which reuse `matches`; `a2a://` resources (Epic 7).

## Questions for the controller

1. **No selection now lists members as tools in the agents mode** (Decided 7). MCP-23 says
   "without it the selection is every agent", and `list_agents` already shows members; but a
   kagent-style client with `?tools=agents` and no `agents=` grows a tool per session. The
   alternative keeps no-selection to the configured agents and lets `*/*` reach members.
2. **A glob or label clash renames instead of refusing** (Decided 8). MCP-23 says two items
   giving one tool name are refused; read literally, a member joining could make a working
   selection refuse every call. I kept the refusal for two exact items only. Confirm, and Task 6
   rewrites that sentence.
3. **A bare glob is in `default`**, so `*` is `default/*` and every agent is `*/*` (MAIL-2's rule
   for a bare name). The alternative is to refuse a bare glob as ambiguous.
4. **The ghost text under a selection now lists selected members** (Decided 9), where today it
   lists configured agents only. Without a selection it still lists configured agents only.
5. **The query is decoded once by Starlette before the grammar**, so a hand-written URL writes a
   comma inside a label value as `%252C`; reading the raw query instead would break every client
   that builds the URL with `urlencode` (which encodes `,` and `;`). Confirm the double encoding.
6. **Cost.** `select` reads the tenant's roster on every scoped call, and one `tools/call` with a
   selection runs it three or four times (validation, `_rewrite`, `require`, `unknown`). I left it
   uncached; a per-request memo is a follow-up if the roster grows.
7. **`GET /agents` reads the `Hotline-Agents` header too** (Decided 10), as MCP-1's header-first
   order; HTTP-2 names only `agents=`. Task 6 says both.
