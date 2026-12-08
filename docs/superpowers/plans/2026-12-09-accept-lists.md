# Accept lists Implementation Plan (#61)

> **History.** Built in #61; do not execute. The controller's rulings on the questions below are
> in the spec rows (TNT-12, TNT-13, MCP-30, MBR-23, CFG-8) and override this plan: labels only from
> a bound member (Question 2), the A2A route's `404` (3), a string only (4), no alias (5). #61
> (kubed-io/hotline#61) is the fourth and last part of Epic 6 (#57), from the design talk of 2026-12-08
> (`wiki/superpowers/plans/2026-12-08-tenants-and-mesh-design.md`, §3.4): an agent says who may
> send to it, in the selection grammar #59 built, matched against the caller's address and
> labels. Its requirements are TNT-12 to TNT-14 (`tenants.md`), MCP-30 (`mcp-surface.md`),
> MBR-23 and MBR-15's `--accepts` (`members.md`) and CFG-8's `accepts` row (`config.md`), on the
> wiki branch `issue-61` (from the family branch `issue-57`). Verified identities (#50, TNT-9)
> and `a2a://` resources (Epic 7) are not built here.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://superpowers/subagent-driven-development/SKILL.md (recommended) or skill://superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A configured agent (its config entry) or a member (at join or registration) may
declare `accepts`, a selection in MCP-23's grammar; a send from a caller it leaves out is
refused exactly as a send to an agent that does not exist, on every door; an answer always
passes; and all of it holds inside the request's tenant.

**Architecture:**
- **One parser.** `domain/selection.py` gains `accepts_of(text)`, the accept-list form of
  `Selection.parse`: the same grammar and matching, its own texts (`accepts item N …`, named by
  position only), no alias.
- **The card carries it, hidden.** `AgentCard.accepts` holds the agent's text, excluded from
  every dump and schema, so the directory builds it once with the card (`_card`, `member_card`)
  and no door can show it.
- **One check, in the directory.** `Directory.require(…, caller=)` refuses a caller the card's
  accepts leave out with `NotAccepted`, a subclass of `UnknownAgent` carrying the ghost's own
  text, before the offline check. `Hub.accept` already turns an `UnknownAgent` from `require`
  into an answer when one is open, so answers pass with no new branch. Every send (MCP paths A
  and B, A2A, `POST /members/{key}/send`, `hotline member send`) goes through `Hub.accept`.

**Tech Stack:** Python 3.11 floor; `kubed-mcp` 0.11 (through `kubed.mcp`); pydantic 2
(`SkipJsonSchema`, `Field(exclude=True)`); `functools.lru_cache`.

**Spec:** TNT-12, TNT-13, TNT-14 (`wiki/superpowers/specs/tenants.md`); MCP-30, MCP-24, MCP-23
(`mcp-surface.md`); MBR-23, MBR-15, MBR-18, MBR-5 (`members.md`); CFG-8 (`config.md`); MAIL-3
(`mail.md`); A2A-7 (`a2a.md`). What this plan adds is marked **Found** (read in the code, or
probed) or **Decided** (a choice the rows left open).

## Global Constraints

- **Worktree and branch.** `/projects/kubed-io/hotline-61`, branch `issue-61`, from `issue-57` at
  `ef768a5` (#58 tenants, #60 `Hotline-Agent` as `namespace/name` and #59 the selection grammar
  merged). Its `wiki/` submodule is on its own branch `issue-61` at `a421986`. Never
  `git add -A`, `git add .` or `commit -a`; stage exact paths. Never stash, never use
  `FETCH_HEAD`. Commits are signed.
- **Out of scope.** Verified identities (#50, TNT-9); hiding a refusing agent from listings
  (Question 1); `a2a://` resources and MCP-29's tool list (Epic 7); a central policy in config
  (design §5). Leave their rows as they are.
- **Python and imports.** 3.11 floor. FastMCP and MCP names through `kubed.mcp`. No new module
  under `kubed/hotline`, so `[tool.setuptools].packages` is unchanged.
- **Front doors hold no rules.** The grammar is `domain/selection.py`; the check is
  `Directory.require`; doors only render `NotAccepted` as they render `UnknownAgent` (A2A's one
  mapping, Decided 9, is a translation).
- **A refusal reveals nothing.** No text, log line or status says "not accepted": a refused send
  is the ghost's answer, word for word, on its door. A log line, where a door writes one, names
  the type only.
- **An address is split and joined only by `config.address`, `canonical` and `display`.**
- **A config or body check quotes no value.** An accept-list refusal names its item by position
  only (`accepts item 2`), never its text.
- **Public hygiene.** `example.com`, invented names (`ops/x`, `cluster/cluster-15`,
  `team=party`), never a homelab hostname.
- **Generated files.** A changed config model or route body regenerates `generated/`
  (`uv run --no-sync python -m kubed.mcp.generate kubed.hotline.main:create_app --write`) and the
  wiki's pages (`uv run --no-sync python scripts/generate_wiki.py`) in the same task.
- **Tests never serve**; a test that joins members takes `engine` (through `state` or `app`),
  so it runs on memory and Redis.
- **The shared test Redis** is persistent and shared with other work: a test uses its own
  `hotline-test-<hex>` prefix through the `engine` or `own_prefix` fixture; never
  `FLUSHALL`/`FLUSHDB`, never a key it did not create.

**Setup and baseline (recorded 2026-12-08 at `ef768a5`, before any change):**

```bash
cd /projects/kubed-io/hotline-61
uv venv && uv pip install -e '.[test]' && uv pip install pip   # .venv is ignored; no lock file
HOTLINE_TEST_REDIS_HOST=<the shared test Redis host> uv run --no-sync pytest -q -p no:cacheprovider
uv run --no-sync ruff check .
uv run --no-sync python scripts/generate_wiki.py --check
uv run --no-sync python -m kubed.mcp.generate kubed.hotline.main:create_app --check
npx --yes @redocly/cli@2 lint --config redocly.yaml generated/openapi.yaml
```

| Check | Baseline |
|---|---|
| pytest (the shared test Redis, both engines) | `2949 passed, 20 skipped in 249.61s` (2969 tests) |
| ruff | `All checks passed!` |
| `generate_wiki.py --check` | exit 0 |
| `kubed.mcp.generate ... --check` | exit 0 |
| Redocly lint | valid |

**Every task ends with** ruff; the full pytest line above (the count only grows); both generate
checks; and the Redocly lint when the task regenerated `generated/openapi.yaml`.

## Found

Probed on the memory engine with the test config's `assistant` and disabled `reviewer`, members
`ops/x` (`team=party`) and `cluster/cluster-15`, the caller `cluster/cluster-15`.

1. **`accepts` is refused everywhere today.** In an agent entry it is gathered as a backend
   setting and fails the load: `agent assistant: accepts is not a per-agent setting of
   openai_responses`. In a register body it is `an unknown field` (400). `hotline member join
   --accepts …` is `hotline member: unrecognized arguments`, exit 2.
2. **Every send goes through `Hub.accept`** (`hub/hub.py:284`): MCP path A (`deliver`, which
   calls `accept` itself), path B, A2A `SendMessage` and `SendStreamingMessage`, `POST
   /members/{key}/send` and `hotline member send` (all `Hub.send`). The caller reaches it as an
   address string; no labels travel with it.
3. **`require` comes before every other check.** `accept` calls `directory.require` first, and
   `require` is `card` (the ghost's `UnknownAgent`) then the offline check. Probed: an empty
   message to `ops/ghost` is `Unknown agent 'ops/ghost'. …`, to `ops/x` it is `send_message needs
   a message, or a decision with task_id.`; to the disabled `reviewer` it is `Agent 'reviewer' is
   currently offline.` So an accept check placed after `require`, or in the hub after it, would
   let a refused caller tell a disabled or an existing agent from a ghost.
4. **The ghost texts.** With no selection: `Unknown agent 'ops/ghost'. Available agents:
   assistant. Call list_agents to inspect.` (the online configured agents only). Under
   `Hotline-Agents: */*`: `… Available agents in this session's Hotline-Agents selection:
   assistant, cluster/cluster-15, ops/x. …` (the selected online agents, members too). An agent
   that is listed there and refuses the caller would read as a contradiction, not a ghost.
5. **An answer already passes the selection.** `accept` catches `UnknownAgent` from `require` and
   tries `_answered`; probed, `ops/x` answering `cluster/cluster-15` under `Hotline-Agents:
   assistant` completes the task. An answer's `to` is the asker, so the same catch covers an
   asker whose accepts leave the answerer out.
6. **The doors' ghost answers.** MCP: a tool error with the text above. `POST
   /members/{key}/send`: `404 {"error":"unknown_agent","detail":"no such agent"}` (a fixed text,
   `http/members.py` `FIXED`, by `isinstance`). `hotline member`: `REFUSED_CODE["unknown_agent"]`
   by `isinstance`. A2A: a ghost URL is `404 {"error":"not_found","detail":"No such agent."}`
   from `rpc.serve`'s `_exists`, before the body is read; an `UnknownAgent` from the hub would be
   `-32602` with the text in A2A's words, and the disabled `reviewer` is `-32602` `Agent
   'reviewer' is currently offline.`.
7. **Labels live on member records only.** `Members.find(tenant, namespace, name)` returns the
   record whatever its presence (probed: `ops/x` → `{'team': 'party'}`); a configured agent has
   none (DOM-1). A self-asserted address that names a member is that member's caller (MCP-2).
8. **Import cycles.** `domain/selection.py` imports `domain/cards.py` (`AgentTool`) and
   `domain/members.py` (`LABEL_KEY`, `MAX_LABEL_VALUE`, `has_control`), so neither can import
   `selection` at module level.
9. **A card is dumped whole.** `AgentView.of` is `card.model_dump(exclude={"metadata"})`; a new
   card field shows on `list_agents` and `GET /agents` unless it is excluded. Probed:
   `SkipJsonSchema[str | None] = Field(None, exclude=True)` is kept on the model and through
   `model_copy`, and is in neither `model_dump()` nor either JSON schema mode.
10. **The join replaces labels; a session registration too** (`hub/members.py` `_join_once`
    `replace` and the candidate; `_register_once` likewise). Heartbeats never touch them.

## Decided

1. **The accept form of the grammar.** `accepts_of(text: str | None) -> Selection` in
   `domain/selection.py`: None is `EVERY`; anything else is `Selection.parse(text,
   source="accepts", quoted=False)`, then an item with an alias is refused. It is
   `functools.lru_cache(maxsize=1024)`-cached (a `Selection` is frozen), since a card's text is
   parsed on every check. Over `MAX_ACCEPTS = 4096` characters is refused first.
2. **The texts.** `Selection.parse` takes `source` (default `"Hotline-Agents"`) and `quoted`
   (default True), and every refusal it writes begins with `source`; `SelectionItem.named`
   takes `quoted`. So the header's texts are unchanged and an accept list's are:
   - `accepts item N must be [alias=]name, [alias=]namespace/name, a glob or label:KEY[=VALUE],
     joined with ';'.` (MCP-23's `SHAPE`, unchanged);
   - `accepts names no agent.` (a blank or all-empty text);
   - `accepts item N can't give an alias.` (`NO_ALIAS = "can't give an alias."`);
   - `accepts is at most 4096 characters.`
   A config validator and the `Registration` validator raise `ValueError(str(refusal))`, so the
   load and the 400 name the field (`agents[0].accepts`, `accepts`) and quote no value.
3. **Who declares it.** `AgentEntry.accepts: str | None = None` (CFG-8);
   `Registration.accepts: str | None = None` and `MemberRecord.accepts: str | None = None`
   (MBR-23). A join or a registration writes it as given, so a re-join without it clears it (it
   replaces, as labels do); a heartbeat never changes it. The text is stored as written.
4. **`--accepts` may repeat** (MBR-15): the values, each stripped, blanks dropped, are joined with
   `,` (a repeat is OR, as MCP-23's header repeat); none left is no `accepts`. A bad one is
   `Registration`'s refusal, a usage error (exit 2).
5. **The card carries it hidden.** `AgentCard.accepts: SkipJsonSchema[str | None] = Field(None,
   exclude=True)`. `_card(entry)` sets `entry.accepts`, `member_card(member)` the record's;
   `open_card` none (nobody holds the name). No door dumps it; `generated/` is unchanged by it.
6. **The caller's match.** The caller is matched as `accepts_of(card.accepts).matches(namespace,
   name, labels)`, `namespace, name = address(caller)`. Its labels are those of the member record
   at that address in the request's tenant, whatever its presence (Found 7), `{}` when a
   configured agent holds the address (the directory's hiding rule) or nobody does. They are read
   at most once per check, and only when a card in question has `accepts`: a send to an agent
   without one reads nothing more than today.
7. **The check is in `require`, between `card` and the offline check** (Found 3):
   `require(tenant, agent, *, scope=EVERY, caller: str | None = None)`. With a `caller` whose
   card refuses it, `require` raises `NotAccepted` with exactly the text `unknown(tenant, agent,
   scope, caller=caller)` writes. Without a `caller` (`A2A.card`, `card://`) nothing is checked:
   discovery is the selection's. Every send but an answer is checked, a follow-up with
   `task_id` or `context_id` included, so a refused follow-up is the ghost's text and never a
   `Task 'tsk_…' not found.`.
8. **The ghost text lists only agents that accept the caller** (Found 4): `unknown(…, caller=)`
   and `card(…, caller=)` leave out of "Available agents" every card whose accepts refuse the
   caller, for a ghost and a refusal alike, so the two read the same once the quoted names are
   swapped. `Hub.accept` passes its caller to `require` and to its own `unknown` (the no-box
   case); `HotlineVisibility._rewrite` passes `caller.agent` to `unknown`.
9. **On A2A a refused send is the route's 404** (Found 6): `NotAccepted` passes through
   `a2a.errors.refusals` unchanged, and `rpc.serve` answers it with `not_found(NO_RPC_AGENT)`, or
   `not_found(NO_DEFAULT)` on `POST /a2a`, the 404 a ghost gets. The check stays in the hub, not
   the route: a route check would 404 the caller's answer (TNT-14) before the hub could see it is
   one. MCP, the members routes and the CLI render it as `UnknownAgent`, by `isinstance`, with no
   change.
10. **An answer passes with no new branch** (Found 5): `NotAccepted` is an `UnknownAgent`, so
    `accept`'s existing catch tries `_answered` and returns the answer; with nothing open it
    re-raises the `NotAccepted`.
11. **Tenants hold by construction.** The card, the member record and the caller's labels are
    all read in the request's tenant; a member's labels in another tenant never count (TNT-4).

## File Structure

| File | Change |
|---|---|
| `kubed/hotline/domain/selection.py` | `source`, `quoted`; `accepts_of` and its texts |
| `kubed/hotline/domain/errors.py`, `domain/__init__.py` | `NotAccepted(UnknownAgent)`; exports |
| `kubed/hotline/domain/cards.py` | `AgentCard.accepts`, hidden |
| `kubed/hotline/backends/base.py` | `AgentEntry.accepts` and its validator |
| `kubed/hotline/domain/members.py` | `Registration.accepts`, `MemberRecord.accepts` |
| `kubed/hotline/hub/members.py` | join and registration write `accepts` |
| `kubed/hotline/member_cli.py` | `--accepts` |
| `kubed/hotline/hub/directory.py` | cards carry it; the check; `caller=` (Task 4) |
| `kubed/hotline/hub/hub.py` | `accept` passes its caller |
| `kubed/hotline/mcp/visibility.py` | `_rewrite` passes its caller to `unknown` |
| `kubed/hotline/a2a/errors.py`, `a2a/rpc.py` | `NotAccepted` is the route's 404 |
| `generated/`, the wiki's `Configuration` and `Endpoints` pages | regenerated (Tasks 2, 3) |
| `tests/test_selection.py`, `test_config.py`, `test_directory.py` | Tasks 1, 2 |
| `tests/test_members.py`, `test_members_routes.py`, `test_member_cli.py` | Task 3 |
| `tests/test_accepts.py` | **New.** The check in the directory and the hub (Task 4) |
| `tests/test_accepts_e2e.py` | **New.** The check through every door (Task 5) |
| wiki specs, `wiki/Clients.md`, `AGENTS.md`, `CHANGELOG.md` | Task 6 |

## Review Focus

1. **A refusal and a ghost read the same on every door**: MCP path B, the agents mode's tool,
   `POST /members/{key}/send` and A2A `SendMessage` and `SendStreamingMessage`; the texts equal
   once `to` is swapped, a disabled refusing agent and an empty message included.
2. **An answer always lands**, from a caller the asker's accepts leave out, on MCP, A2A and the
   members route; and the same caller's next new message is refused again.
3. **Labels are the tenant's and the address's**: a label held in another tenant, or by a
   configured agent's address, never admits a caller; a self-asserted address naming a labelled
   member does (Question 2).
4. **No accepts, no cost**: a send to an agent without `accepts` reads no caller labels, and
   every existing send test passes unchanged.
5. **`accepts` never leaks**: not on `list_agents`, `GET /agents`, an A2A card or `card://`, not
   in `generated/`, and no refusal or config error quotes its text.

---

### Task 1: The accept form of the grammar (TNT-12)

**Files:** `kubed/hotline/domain/selection.py`, `kubed/hotline/domain/__init__.py`,
`tests/test_selection.py`.

**Interfaces:**
- Produces: `Selection.parse(value: str | None, *, source: str = "Hotline-Agents", quoted: bool =
  True) -> Selection`; `SelectionItem.named(*, quoted: bool = True) -> str`;
  `accepts_of(text: str | None) -> Selection` (cached); constants `ACCEPTS = "accepts"`,
  `NO_ALIAS`, `MAX_ACCEPTS = 4096`; `accepts_of` exported from `kubed.hotline.domain`.

- [ ] **Write failing tests** in `tests/test_selection.py`:
  - `test_no_accepts_is_every_caller`: `accepts_of(None) is EVERY`.
  - `test_accepts_match_an_address_or_labels`: `accepts_of("*/cluster-*, label:team=party")`
    matches `("cluster", "cluster-15", {})` and `("ops", "x", {"team": "party"})`, not
    `("ops", "x", {})`; `accepts_of("*/cluster-*;label:team=party")` matches only the first
    with `team=party`.
  - `test_a_bad_accepts_item_is_named_by_position_only`, parametrised over `Bad`, `a/b/c`,
    `label:k=%zz`, `x;`, `label:k=a b`: `accepts_of("ok," + bad)` raises `InvalidSelection`
    whose text is `f"accepts item 2 {SHAPE}"`.
  - `test_accepts_names_no_agent`, over `""`, `" "`, `" , "`: `"accepts names no agent."`.
  - `test_accepts_take_no_alias`, over `r=ops/a`, `r=x`: `f"accepts item 1 {NO_ALIAS}"`
    (`"accepts item 1 can't give an alias."`).
  - `test_an_over_long_accepts_is_refused`: `"a," * 2049` is `"accepts is at most 4096
    characters."`; `"a" * 64` is fine.
  - `test_the_header_texts_are_unchanged`: `Selection.parse("ok,Bad")` is still
    `f"Hotline-Agents item 2 'Bad' {SHAPE}"`, and `Selection.parse(" , ")` `Hotline-Agents
    names no agent.`
- [ ] **Run them:** `uv run --no-sync pytest -q tests/test_selection.py`. Expected: FAIL (no
  `accepts_of`).
- [ ] **Implement** Decided 1-2. `_item` takes `source` and `quoted` and passes them to the texts;
  `accepts_of` checks the length, parses, then refuses the first item with an alias.
- [ ] **Run the task's checks.** Commit: `feat(selection): the accept-list form of the grammar
  (#61)`.

### Task 2: A configured agent declares `accepts` (CFG-8)

**Files:** `kubed/hotline/backends/base.py`, `kubed/hotline/domain/cards.py`,
`kubed/hotline/hub/directory.py` (`_card` only), `generated/`, the wiki's `Configuration` page,
`tests/test_config.py`, `tests/test_directory.py`.

**Interfaces:**
- Consumes: `accepts_of` (Task 1).
- Produces: `AgentEntry.accepts: str | None`; `AgentCard.accepts: SkipJsonSchema[str | None] =
  Field(None, exclude=True)`, set by `Directory._card`.

- [ ] **Write failing tests:**
  - `tests/test_config.py::test_accepts_default_to_every_caller`:
    `agents(AGENT).agents[0].accepts is None`.
  - `test_accepts_load_as_written`: `{**AGENT, "accepts": "*/cluster-*, label:team=party"}`
    loads with that text, and the same through `HOTLINE_AGENTS` JSON (as
    `test_a_bad_tenants_list_fails_through_the_env_json` loads).
  - `test_a_bad_accepts_fails_the_load_naming_the_field`, over `ok,Bad`, `r=ops/a`, `""`:
    `ValueError` matching `agents\[0\]\.accepts`, and `"Bad"`, `"ops/a"` are not in its text.
  - `tests/test_directory.py::test_a_configured_cards_accepts_are_hidden`: an app whose
    `assistant` has `accepts: "*/cluster-*"`; `Directory.card(DEFAULT_TENANT, "assistant")`
    has `accepts == "*/cluster-*"`; `"accepts"` is in neither `card.model_dump()` nor
    `AgentView.of(card).model_dump()`, nor in the JSON of `GET /agents?status=all`.
- [ ] **Run them:** `uv run --no-sync pytest -q tests/test_config.py tests/test_directory.py -k
  accepts`. Expected: FAIL (the load refuses `accepts`, Found 1).
- [ ] **Implement** Decided 3 and 5 for the entry. The field's description: "Who may send to the
  agent (TNT-12): a selection in Hotline-Agents' grammar, matched against the caller's address
  and labels. Every caller in its tenant when unset; an answer always passes." Its
  `field_validator` calls `accepts_of` and raises `ValueError(str(refused))`. Regenerate
  `generated/` and the wiki's pages; the config schema and `Configuration` gain the field, and
  `openapi.yaml` does not change.
- [ ] **Run the task's checks.** Commit: `feat(config): an agent's accepts (#61)`.

### Task 3: A member declares `accepts` (MBR-23, MBR-15)

**Files:** `kubed/hotline/domain/members.py`, `kubed/hotline/hub/members.py`,
`kubed/hotline/hub/directory.py` (`member_card` only), `kubed/hotline/member_cli.py`,
`generated/openapi.yaml`, the wiki's `Endpoints` page, `tests/test_members.py`,
`tests/test_members_routes.py`, `tests/test_member_cli.py`.

**Interfaces:**
- Consumes: `accepts_of` (Task 1), `AgentCard.accepts` (Task 2).
- Produces: `Registration.accepts: str | None`, `MemberRecord.accepts: str | None`;
  `member_card` sets `AgentCard.accepts`; `hotline member join --accepts SELECTION` (repeatable).

- [ ] **Write failing tests:**
  - `tests/test_members.py::test_a_join_keeps_its_accepts_and_a_rejoin_replaces_them`: join
    `ops/x` with `accepts="*/cluster-*"`: `Members.find(...).record.accepts == "*/cluster-*"`
    and its card's `accepts` is the same; a re-join with `accepts="ops/*"` replaces it; one
    without clears it to None.
  - `test_a_registration_keeps_its_accepts`: a session registers (`member_id`, `harness`) with
    `accepts="label:team=party"`; its record holds it; a re-registration without clears it.
  - `test_a_heartbeat_keeps_accepts`: after a heartbeat with a new title, the text is unchanged.
  - `tests/test_members_routes.py::test_register_takes_accepts`: `POST /members/register` with
    `accepts` is 200, and the record holds it.
  - `test_a_bad_accepts_is_400_naming_the_item_by_position`: body `accepts: "ok,Bad"` is `400`
    `{"error": "invalid_request", "detail": f"accepts: Value error, accepts item 2 {SHAPE}"}`.
  - `tests/test_member_cli.py::test_join_sends_accepts` (both transports, through `setup`):
    `join(setup, capsys, "--accepts", "*/cluster-*", "--accepts", " ", "--accepts",
    "label:team=party")`; the record (a `Setup.record(namespace, name)` helper reading
    `Members.find` on the setup's loop) holds `"*/cluster-*,label:team=party"`; a join without
    the flag holds None.
  - `test_a_bad_accepts_is_a_usage_error`: `--accepts Bad` exits 2 and stderr reads
    `accepts: Value error, accepts item 1 {SHAPE}`; nothing is joined.
- [ ] **Run them:** `uv run --no-sync pytest -q tests/test_members.py tests/test_members_routes.py
  tests/test_member_cli.py -k accepts`. Expected: FAIL (`an unknown field`, `unrecognized
  arguments`).
- [ ] **Implement** Decided 3-5 for members. `Registration`'s `field_validator("accepts")` imports
  `accepts_of` inside its body (Found 8). `_join_once`'s `replace` and candidate, and
  `_register_once`'s record and `replace`, write `reg.accepts` beside `reg.labels`. The
  argument is `join.add_argument("--accepts", action="append", default=[])`. Regenerate
  `generated/` and the wiki's pages: `Registration` gains `accepts` in `openapi.yaml`.
- [ ] **Run the task's checks**, with the Redocly lint. Commit: `feat(members): a member's
  accepts (#61)`.

### Task 4: The check (TNT-13, TNT-14, MCP-30)

**Files:** `kubed/hotline/domain/errors.py`, `kubed/hotline/domain/__init__.py`,
`kubed/hotline/hub/directory.py`, `kubed/hotline/hub/hub.py`, `kubed/hotline/mcp/visibility.py`,
`tests/test_accepts.py` (new).

**Interfaces:**
- Consumes: `accepts_of` (Task 1); `AgentCard.accepts` (Tasks 2, 3).
- Produces: `class NotAccepted(UnknownAgent)` (exported);
  `Directory._labels_of(tenant: str, caller: str) -> dict[str, str]` (Decided 6);
  `Directory._accepting(tenant: str, cards: list[AgentCard], caller: str) -> list[AgentCard]`
  (the cards whose accepts take the caller; labels read at most once, only if a card has
  accepts); `card(tenant, agent, *, scope=EVERY, caller: str | None = None)`,
  `require(tenant, agent, *, scope=EVERY, caller: str | None = None)`,
  `unknown(tenant, agent, scope, *, caller: str | None = None, error: type[UnknownAgent] =
  UnknownAgent) -> UnknownAgent`.

- [ ] **Write failing tests** in `tests/test_accepts.py`. Its `app` fixture is
  `create_app({**engine, "backends": BACKENDS, "agents": [...]})` with `assistant` (no
  accepts), `guarded` (`accepts: "*/cluster-*"`) and a disabled `shut` (`accepts: "ops/*"`);
  members are joined with `Members.register` and `Registration(..., accepts=...)`. A helper
  `ghost_of(text, to, ghost)` swaps the quoted names. Through `Hub.accept` (as
  `test_hub_accept.py` calls it) unless named:
  - `test_a_caller_outside_accepts_is_refused_as_a_ghost`: `ops/y` to `guarded` raises
    `NotAccepted` whose text equals `ops/y`'s send to `ghost` with the names swapped:
    `Unknown agent 'guarded'. Available agents: assistant. Call list_agents to inspect.`
  - `test_a_caller_inside_accepts_is_accepted`: `cluster/cluster-15` to `guarded` is a task.
  - `test_a_members_accepts_match_labels`: member `ops/x` accepting `label:team=party`; a
    member `ops/p` labelled `team=party` is accepted, `ops/q` labelled `team=ops` refused.
  - `test_a_self_asserted_caller_has_the_labels_of_the_member_it_names`: `ops/p` without its
    key and token (the bare address) is accepted by `ops/x` above.
  - `test_the_listing_leaves_out_agents_that_refuse_the_caller`: members `cluster/cluster-15`
    (no accepts) then `ops/x` (accepting `*/cluster-*`) joined, the caller `ops/y` not a member;
    under `Selection.parse("*/*")`, `ops/y`'s refusal from `ops/x` and its send to `ops/ghost`
    both list exactly `assistant, cluster/cluster-15` (no `guarded`, `ops/x` or `shut`).
  - `test_a_disabled_agent_refuses_an_outsider_as_a_ghost`: `shut` accepts `ops/*`, so
    `cluster/c`'s send to it is the ghost text (refused before the offline check) and `ops/y`'s
    is `Agent 'shut' is currently offline.`
  - `test_a_refused_empty_or_follow_up_send_reads_as_a_ghost`: `ops/y` to `guarded` with
    `message=""`, and with `task_id="tsk_" + "0" * 32`, are the ghost text, not
    `send_message needs a message…` or `Task '…' not found.`
  - `test_an_answer_passes_accepts`: members `ops/x` (accepting `*/cluster-*`) and `ops/y`;
    `ops/x` sends to `ops/y`;
    `ops/y`'s send to `ops/x` completes that task (`TaskState.COMPLETED`); its next send to
    `ops/x` is `NotAccepted`.
  - `test_accepts_hold_per_tenant`: `ops/p` labelled `team=party` in `personal`, and `ops/x`
    accepting `label:team=party` in `work`: `ops/p`'s send in `work` is refused; a member
    `ops/x` in `personal` with no accepts takes `ops/p`'s send there.
  - `test_a_configured_address_lends_no_labels`: a member record under `default/assistant`
    (written with `MemberRecords.write`, as `test_members_directory.py` writes a stray one)
    labelled `team=party` does not admit the caller `assistant` to a member `ops/x` accepting
    `label:team=party`.
  - `test_no_accepts_reads_no_labels`: with `Directory._labels_of` monkeypatched to raise, a
    send to `assistant` and to a member without accepts are accepted.
  - `test_discovery_is_unchanged`: `Directory.card(tenant, "guarded")` and `cards()` still give
    `guarded` with no caller.
  - `test_a_stale_agent_tool_lists_only_accepting_agents` (`tests/test_accepts.py`, over
    `over_http` with `Hotline-Tools: agents`, `Hotline-Agents: */*`, `Hotline-Agent: ops/y`):
    calling `nobody` is the ghost text that lists no `ops/x`.
- [ ] **Run them:** `uv run --no-sync pytest -q tests/test_accepts.py`. Expected: FAIL (no
  `NotAccepted`; every send accepted).
- [ ] **Implement** Decided 6-8, 10 and 11. `card` passes `caller` to `unknown`; `require` reads
  the card, then `if caller is not None and not await self._accepting(tenant, [card], caller):
  raise await self.unknown(tenant, agent, scope, caller=caller, error=NotAccepted)`, then the
  offline check; `unknown` filters its listed cards through `_accepting` when given a caller and
  builds `error.worded(...)`. `Hub.accept` passes `caller=caller` to `require` and to its
  no-box `unknown`; `_rewrite` passes `caller=caller.agent`.
- [ ] **Run the task's checks.** Commit: `feat(directory): accept lists refuse as a ghost (#61)`.

### Task 5: Every door (A2A-7, MBR-5, MCP-30)

**Files:** `kubed/hotline/a2a/errors.py`, `kubed/hotline/a2a/rpc.py`,
`tests/test_accepts_e2e.py` (new).

**Interfaces:**
- Consumes: `NotAccepted` and the check (Task 4).
- Produces: `a2a.errors.refusals` re-raises `NotAccepted` unchanged; `rpc.serve` answers it with
  `not_found(NO_DEFAULT if default else NO_RPC_AGENT)`.

- [ ] **Write failing tests** in `tests/test_accepts_e2e.py`, on `engine` with the Task 4
  agents and members, `over_http` for MCP and an `httpx2.ASGITransport` client with the
  lifespan for the routes (as `test_mail.py`'s A2A test):
  - `test_mcp_send_reads_as_a_ghost`: `send_message` from `Hotline-Agent: ops/y` to `guarded`
    and to `ghost`: tool errors equal once swapped.
  - `test_the_agents_mode_tool_reads_as_a_ghost`: under `Hotline-Tools: agents`,
    `Hotline-Agents: */*`, `ops/y` calls the `x` tool (`ops/x` accepting `*/cluster-*`): the
    ghost text for `ops/x`.
  - `test_the_members_route_reads_as_a_ghost`: member `ops/y` posts `/members/{key}/send` to
    `ops/x` and to `ops/ghost`: both `404 {"error": "unknown_agent", "detail": "no such
    agent"}`.
  - `test_a2a_send_reads_as_a_ghost`: `SendMessage` from `Hotline-Agent: ops/y` to
    `/agents/ops/x/a2a` and to `/agents/ops/ghost/a2a` are both `404 {"error": "not_found",
    "detail": "No such agent."}`; the same for `SendStreamingMessage`.
  - `test_a2a_default_endpoint_refusal_is_no_default`: an app whose sole configured agent
    accepts `*/cluster-*`; `POST /a2a` from `ops/y` is `404` `No default agent.`; from
    `cluster/c` it is a task.
  - `test_an_answer_lands_through_every_door`, parametrised over MCP `send_message`, A2A
    `SendMessage` and `POST /members/{key}/send`: `ops/x` (accepting `*/cluster-*`) mails
    `ops/y`; `ops/y`'s send to `ops/x` through the door completes the task.
  - `test_an_accepted_caller_still_sends_through_every_door`: `cluster/cluster-15` to `ops/x`
    over MCP and A2A is a submitted task.
- [ ] **Run them:** `uv run --no-sync pytest -q tests/test_accepts_e2e.py`. Expected: the A2A
  tests FAIL (`-32602`); the others pass from Task 4.
- [ ] **Implement** Decided 9: in `refusals`, `except NotAccepted: raise` before `except
  HotlineError`; in `serve`'s `try`, `except NotAccepted: return not_found(...)` beside `except
  A2AError`.
- [ ] **Run the task's checks.** Commit: `feat(a2a): a refused send is the route's 404 (#61)`.

### Task 6: The spec, AGENTS.md and CHANGELOG

- [ ] **The wiki, on its `issue-61` branch:**
  - `tenants.md`: TNT-12, TNT-13, TNT-14 lose *(proposed)*. TNT-12 adds "matched against the
    caller's address and the labels of the member at that address in the tenant". TNT-13 adds
    Decided 7-9 in a sentence each: the check precedes every other refusal (an offline agent
    included); the ghost text lists only agents that accept the caller; on A2A it is the
    route's `404`. And: "Discovery is the selection's: an agent that refuses a caller is still
    listed to it." The intro's "(built)… accept lists (*proposed*)" in `Specification.md` line 42
    reads built.
  - `mcp-surface.md` MCP-30 loses *(proposed)*; MCP-24's ghost sentence adds "less any agent
    whose accepts leave the caller out (TNT-13)".
  - `config.md` CFG-8's `accepts` row loses *(proposed)* and reads "a selection (MCP-23), at most
    4096 characters, no alias".
  - `members.md` MBR-23 loses *(proposed)* and adds "a registration's replaces it too; a
    heartbeat never changes it"; MBR-15 adds "`--accepts` may repeat; the values are joined
    with `,`".
  - `a2a.md` A2A-7: "An unknown agent is `404`, and so is a send its agent's accepts refuse
    (TNT-13)".
  - `wiki/Clients.md`: the `member join` example gains `--accepts '*/cluster-*'`.
  - Regenerate the pages, check them, commit the wiki and push its branch first.
- [ ] **`AGENTS.md`**, under **Learned invariants**, after the selection's: "**An accept list is
  checked once, in `Directory.require`.** Between the card and the offline check, so a refused
  send is `NotAccepted`, an `UnknownAgent` with the ghost's text, before anything else could
  tell; `Hub.accept`'s catch turns it into an answer when one is open. `AgentCard.accepts` is
  never dumped. A door renders `NotAccepted` as `UnknownAgent`, except A2A's route `404`."
- [ ] **`CHANGELOG.md`** `[Unreleased]` under `### Added`: "An agent's `accepts` (in its config
  entry, or `hotline member join --accepts`) says which callers may send to it, in the
  `Hotline-Agents` grammar; anyone else is answered as if it did not exist, and answers always
  get through."
- [ ] **Run the task's checks.** Commit the repo's changes and the wiki pointer: `docs: accept
  lists are built (#61)`.

---

## Self-review

- **Rows covered.** TNT-12's declarations (Tasks 2, 3) and match (1, 4); TNT-13 and MCP-30's
  ghost (4, 5); TNT-14's answers (4, 5); CFG-8's `accepts` (2); MBR-23 and MBR-15's `--accepts`
  (3); TNT-4's tenant (4).
- **Left for others.** Verified identities (#50); hiding refusing agents from listings
  (Question 1); Epic 7's resources.
- **Type consistency.** `accepts_of(text) -> Selection` in Tasks 1-4; `AgentCard.accepts: str |
  None` in 2-4; `caller: str | None` on `card`, `require`, `unknown` in 4 and 5; `NotAccepted`
  in 4 and 5.
- **Proportion.** Six tasks; Task 4 holds the only behaviour change, and it is one branch in
  `require` plus a filter in `unknown`.

## Questions for the controller

1. **Discovery is unchanged** (Decided 7). A refusing agent is still listed by `list_agents`,
   the agents mode, `GET /agents`, `card://` and its A2A card, so a refused caller can see it
   exists; the refusal itself reads as a ghost and says nothing more. The issue says the
   refusal "reveals nothing"; hiding the agent too would put the check in every listing and
   every card fetch. I kept listings as the selection's (design §3.4, "the selection decides
   what a caller sees"). Confirm, or Task 4 grows a filter in `_chosen`.
2. **A self-asserted caller has the labels of the member it names** (Decided 6), as MCP-2 makes
   it that member's caller. The stricter reading takes labels only from a bound member (key and
   token), so a label item admits only verified-by-token callers. Until #50 both are honest-only.
3. **On A2A a refused send is the route's 404** (Decided 9), not the hub's `-32602`. It reads as
   a ghost only for the send: the 404 comes after the body is validated, and the card fetch
   still answers. The alternative keeps `-32602` with the unknown-agent text, as other hub
   refusals are.
4. **`accepts` is a string only** (CFG-8, MBR-23); `--accepts` may repeat (Decided 4). A YAML
   list in config, joined with `,`, is a small addition if wanted.
5. **An alias in `accepts` is refused**, and its length is capped at 4096 (Decided 1-2). Neither
   is in the rows; both keep a member record bounded and a meaningless alias from passing.

## Later

- A YAML list for `accepts` in config, joined with `,` (Question 4).
- Hiding a refusing agent from listings and cards (Question 1), if a caller should not see it.
