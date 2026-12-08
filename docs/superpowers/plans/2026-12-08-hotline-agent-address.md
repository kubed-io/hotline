# Hotline-Agent as namespace/name Implementation Plan (#60)

> **History.** Built in #60 (kubed-io/hotline#60), on `issue-60`. #60 is the third sub-issue of
> Epic 6 (#57), from the design talk of 2026-12-08 (`wiki/superpowers/plans/2026-12-08-tenants-and-mesh-design.md`, §3.5): a
> self-asserted caller names itself `namespace/name`, so a hook can call as
> `cluster/cluster-15`. Its requirements are MCP-1's `Hotline-Agent` row, MCP-2 and A2A-8 in the
> wiki spec (branch `issue-60`, from the family branch `issue-57`). #59 (the selection grammar,
> MCP-23) and #61 (accept lists) are not built here, nor the hooks of #18 that will send it.
>
> **Do not execute: this plan is history.**

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://superpowers/subagent-driven-development/SKILL.md (recommended) or skill://superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `Hotline-Agent` and `?agent=` take `namespace/name` as well as a bare name, which is
`default/<name>`, and the caller is that address everywhere: `alice` and `default/alice` are one
caller, `cluster/cluster-15` is its own, and the pair key, a task's caller, its contexts and
indexes, the carry and a message's `from` all name it the same way.

**Architecture:**
- **One parser at the door.** `caller._agent` reads the value as an address with
  `config.address()`, refuses one whose parts aren't slugs (naming the header, quoting nothing),
  and returns `config.canonical()`. `caller_of` and `agent_of` (A2A) both go through it.
- **`Caller.agent` is always an address.** A field validator canonicalises it, defaults included,
  so a `Caller` built anywhere (a door, the carry, a test) holds `<namespace>/<name>`, and
  everything below the doors gets the address it already gets from a member.
- **Shown with `display`.** A message's `from` and the instructions' "You are …" show the bare
  name in `default` and `namespace/name` elsewhere, as `TaskView.agent` does.

**Tech Stack:** Python 3.11 floor; `kubed-mcp` 0.11 (through `kubed.mcp`); pydantic 2.

**Spec:** MCP-1, MCP-2 (`wiki/superpowers/specs/mcp-surface.md`), A2A-8 (`a2a.md`), MAIL-2's
bare-name rule (`mail.md`), MBR-7's `from` (`members.md`), STA-1's `<caller>` (`state.md`). What
this plan adds is marked **Found** (read in the code, or probed) or **Decided** (a choice the
rows left open).

## Global Constraints

- **Worktree and branch.** `/projects/kubed-io/hotline-60`, branch `issue-60`, from `issue-57` at
  `2349bed`. Its `wiki/` submodule is on its own branch `issue-60`. Never `git add -A`,
  `git add .` or `commit -a`; stage exact paths. Never stash, never use `FETCH_HEAD`.
- **#59 runs beside this.** Stay out of `domain/selection.py`, `hub/directory.py`'s `select` and
  the `Hotline-Agents` parsing in `caller_of`; touch `caller.py` only where the agent is read.
- **Python and imports.** 3.11 floor. FastMCP and MCP names through `kubed.mcp`. No new module,
  so `[tool.setuptools].packages` is unchanged.
- **Front doors hold no rules.** The address rule is `caller._agent` and `Caller`'s validator;
  no tool, route or A2A method parses a caller.
- **An address is split and joined only by `config.address`, `canonical` and `display`.**
- **No refusal quotes what the client sent.** The text names the header (`Hotline-Agent`), as
  the tenant's does.
- **Below the doors a caller is an address by contract, not by check.** The hub and the records
  take any `str` as before; a test that seeds through the hub and reads through a door seeds
  with the address (`"default/a2a"`, `"default/alice"`), never by changing the header.
- **Public hygiene.** `example.com`, invented names (`alice`, `ops/bob`, `cluster/cluster-15`),
  never a homelab hostname.
- **Generated files.** A changed route parameter description regenerates `generated/`
  (`uv run --no-sync python -m kubed.mcp.generate kubed.hotline.main:create_app --write`) and the
  wiki's pages (`uv run --no-sync python scripts/generate_wiki.py`) in the same task.
- **Tests never serve**; a record test takes `engine`, so it runs on memory and Redis.
- **Shared Redis** (`redis.data`, persistent, shared with other work): a test uses its own
  `hotline-test-<hex>` prefix through the `engine` or `own_prefix` fixture; never
  `FLUSHALL`/`FLUSHDB`, never a key it did not create.

**Setup and baseline (recorded 2026-12-08 at `2349bed`, before any change):**

```bash
cd /projects/kubed-io/hotline-60
uv venv && uv pip install -e '.[test]' && uv pip install pip   # .venv is ignored; no lock file
HOTLINE_TEST_REDIS_HOST=redis.data uv run --no-sync pytest -q -p no:cacheprovider
uv run --no-sync ruff check .
uv run --no-sync python scripts/generate_wiki.py --check
uv run --no-sync python -m kubed.mcp.generate kubed.hotline.main:create_app --check
npx --yes @redocly/cli@2 lint --config redocly.yaml generated/openapi.yaml
```

| Check | Baseline |
|---|---|
| pytest (Redis `redis.data`, both engines) | `2697 passed, 20 skipped in 201.85s` (2717 tests) |
| ruff | `All checks passed!` |
| `generate_wiki.py --check` | exit 0 |
| `kubed.mcp.generate ... --check` | exit 0 |
| Redocly lint | valid |

**Every task ends with** ruff; the full pytest line above (the count only grows); both generate
checks; and the Redocly lint when Task 2 changed a parameter description.

## Found

1. **The door takes a slug only.** `_agent` (`caller.py:91`) checks `backends.base.SLUG` and
   refuses with `slug_refusal("Hotline-Agent")`. Probed through `caller_of` and `agent_of`, as a
   header and as `?agent=`: `alice` is `alice`; `default/alice`, `cluster/cluster-15`, `a/b/c`
   and `claude:abc` are all refused with `Hotline-Agent must be a slug: …`. The carry writes
   `caller_of(request).agent` (`carried`, `caller.py:251`), so `hotline-carried-agent: alice`.
2. **A bare caller is stored bare, except in the pair key.** Probed: `Hotline-Agent: alice` sends
   to member `ops/bob`. The store holds `t:default:ctx:alice:ops/bob:<ctx>`,
   `t:default:idx:caller:alice`, `t:default:idx:ctx:alice:…`, and
   `t:default:pair:default/alice:ops/bob`: `pair_key` canonicalises (`records.py:93`), the other
   builders don't. `TaskRecord.caller` is `alice`, and the message bob takes says
   `from: alice` (`Mail.post`, `mail.py:170`, writes `record.caller`).
3. **A member is always canonical.** `Members.identify` returns `f"{namespace}/{name}"`
   (`members.py:460`), `default/x` included, and `caller_of` puts it in `Caller.agent`. So
   today a member `default/alice` and a self-asserted `alice` share a pair (bob's answer to
   `alice` completes the self-asserted caller's task, since `_answer` compares canonically,
   `hub.py:465`) but not tasks: probed, the member's `get_task` on `alice`'s task is
   `Task '…' not found.` (`Hub.get` compares `record.caller != caller` raw, `hub.py:1307`), and
   `list_tasks` as `default/alice` is empty. A member in `default` sends `from: default/x`; a
   self-asserted caller sends `from: alice`.
4. **Where `default/` is assumed.** `config.address()` (`rpartition("/")`, `default` without a
   slash) for agents everywhere; `pair_key` and `_answer`, `_end_superseded` (`hub.py:540`) for
   callers. Nothing else canonicalises a caller.
5. **The anonymous callers.** `ANONYMOUS = "anonymous"`, `A2A_ANONYMOUS = "a2a"`
   (`caller.py:29-31`); `caller_of()` off HTTP builds `Caller(agent=default)` without `_agent`
   (`caller.py:187`); `Caller.agent` defaults to `ANONYMOUS`.
6. **Where a caller is shown.** `Mail.post`'s `from` and the instructions' `_who`
   (`mcp/instructions.py:22`). `TaskView` shows the agent, never the caller; the A2A mapping
   shows neither. The A2A OpenAPI parameters `CALLER`/`CALLER_QUERY` (`a2a/routes.py:29-38`)
   say only "The caller. Defaults to a2a (A2A-8)."
7. **Sizing.** With a prototype of Decided 1-3 in a scratch copy, 88 existing tests fail on the
   memory engine (more on Redis), in 15 files: `test_a2a_conformance` 2, `test_a2a_rpc` 18,
   `test_a2a_send` 5, `test_a2a_stream` 8, `test_agent_tools` 2, `test_caller` 7, `test_e2e` 10,
   `test_hub_cancel` 3, `test_mail_e2e` 5, `test_member_send` 3, `test_tenant_isolation` 1,
   `test_tenants_e2e` 5, `test_tenants` 1, `test_tools` 17, `test_visibility` 1. Every one reads
   back, through the hub, a caller a door wrote (`hub.get(DEFAULT_TENANT, "a2a", …)`,
   `list_tasks(…, "alice", …)`) or seeds through the hub with a bare name and reads through a
   door.

## Decided

1. **The grammar.** A `Hotline-Agent` or `?agent=` value, stripped, is a name or
   `namespace/name`, each part `SLUG` (`^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$`), split by
   `config.address()`; at most one `/`. A blank value is unset (the default), as now. The query
   is percent-decoded by Starlette, so `?agent=cluster%2Fcluster-15` is `cluster/cluster-15`; a
   header is not decoded, so `Hotline-Agent: cluster%2Fx` is refused. No glob, label or
   `member_id` (MCP-1's `claude:<session id>` is not built, Question 3).
2. **The refusal**, one constant `caller.BAD_AGENT`:
   `Hotline-Agent must be a name or namespace/name, each a slug: lowercase letters, digits and
   hyphens, at most 64 characters.` The same text for the header and the query, on MCP (tool
   error on `tools/call`, `MCPError(INVALID_REQUEST)` elsewhere) and A2A (`-32602`), as now.
3. **The caller is canonical.** `_agent(value, default) -> str` returns
   `canonical(value or default)`. `Caller.agent` is `Field(default=ANONYMOUS,
   validate_default=True)` with a `field_validator` that returns `canonical(value)` and raises
   `ValueError("a caller is an address")` when a part isn't a slug (a programming error: the door
   refused first). `ANONYMOUS` and `A2A_ANONYMOUS` keep their names (`anonymous`, `a2a`) as the
   display; the caller they give is `default/anonymous`, `default/a2a`.
4. **The carry keeps the address.** `carried()` writes the canonical `caller_of(request).agent`;
   a worker reads it through `_agent`, so a carry written before this change (`alice`) is
   `default/alice`.
5. **Shown with `display`.** `Mail.post` writes `"from": display(*address(record.caller))`;
   `_who` says `You are '<display>'.`. So a member in `default` now sends `from: x`, not
   `default/x`, and `send_message(to=<its from>)` still reaches the pair (MAIL-2). The
   instructions stay under 800 characters with the longest address (129 characters).
6. **A member still wins.** With member headers that resolve, the caller is the member's
   address whatever `Hotline-Agent` says (MCP-2), and a bad `Hotline-Agent` is still refused
   before that, as now.
7. **No migration.** Records written with a bare caller (only by the unreleased #58 build) are
   not read as the address; nothing converts them.
8. **No enforcement below the doors.** The hub and records keep taking a `str`; the existing
   ~200 hub and records test sites that pass `"alice"` stay as they are (Question 2).

## File Structure

| File | Change |
|---|---|
| `kubed/hotline/caller.py` | `BAD_AGENT`, `_agent` reads an address, `Caller.agent` validator |
| `kubed/hotline/hub/mail.py` | `post`'s `from` is `display` |
| `kubed/hotline/mcp/instructions.py` | `_who` shows `display` |
| `kubed/hotline/a2a/routes.py` | `CALLER`, `CALLER_QUERY` descriptions |
| `generated/openapi.yaml`, wiki generated pages | regenerated (Task 2) |
| `tests/test_caller.py`, `tests/test_a2a_rpc.py` | the grammar, the refusal, the carry |
| `tests/test_mail.py`, `tests/test_member_send.py`, `tests/test_visibility.py` | the display |
| `tests/test_caller_address.py` | **New.** One caller per address, every door (Task 3) |
| the 15 files of Found 7 | expectations become the address (Task 2) |
| wiki specs, `wiki/Clients.md`, `AGENTS.md`, `CHANGELOG.md` | Task 4 |

## Review Focus

1. **`alice` and `default/alice` are one caller** on every door and on a path A worker: tasks,
   contexts, listings, the pair, the answer. A test that passes only because the hub was seeded
   with the matching bare name proves nothing.
2. **A self-asserted address equal to a member's** is that member for tasks and pairs (MCP-2,
   the hook case) but never gets its mail: taking needs the key and token.
3. **A malformed value is refused naming the header and quoting nothing**: `a/b/c`, `/x`, `x/`,
   `x//y`, `X/y`, `x /y`, `*/x`, `label:x`, `claude:abc`, a 65-character part, `%2F` in a header;
   while `%2F` in the query is a slash.
4. **Display is only for showing.** No key, record or comparison holds a bare caller after a
   door; `from` and the instructions show one in `default`, and an answer to either form lands.
5. **The defaults.** An unnamed MCP caller is `default/anonymous`, an unnamed A2A caller
   `default/a2a`, and each still reads its own tasks through its door.

---

### Task 1: A sender is shown by its display address (MBR-7, MAIL-2)

**Files:** `kubed/hotline/hub/mail.py`, `kubed/hotline/mcp/instructions.py`, `tests/test_mail.py`,
`tests/test_member_send.py`, `tests/test_visibility.py`.

**Interfaces:** Produces nothing new: `from` and `_who` use `config.display(*config.address(x))`.

- [ ] **Write failing tests**, on both engines where they take `engine`:
  - `test_mail.py::test_a_message_from_a_caller_in_default_is_from_its_bare_name`: a hub send
    from `"default/alice"` to a member; the taken message has `from == "alice"`.
  - `test_mail.py::test_a_message_from_another_namespace_keeps_it`: from `"ops/x"`, `from ==
    "ops/x"`.
  - `test_member_send.py::test_a_members_message_in_default_is_from_its_bare_name`: a member
    `default/x` sends over MCP with its key and token; the recipient takes `from == "x"`.
  - `test_member_send.py::test_an_answer_to_the_shown_from_reaches_the_pair`: the recipient
    sends `to=<from>` (`x`) and the sender's task is `completed`, nothing posted to `x`'s box.
  - `test_visibility.py::test_the_instructions_show_the_caller_as_displayed`:
    `INSTRUCTIONS["directory"](Caller(agent="default/bob", …))` holds `You are 'bob'.`;
    `ops/bob` holds `You are 'ops/bob'.`.
  - `test_visibility.py::test_the_instructions_fit_with_the_longest_address`: with
    `Caller(agent=f"{'a' * 64}/{'b' * 64}", …)`, every mode's text is under 800 characters.
- [ ] **Run them:** `uv run --no-sync pytest -q tests/test_mail.py tests/test_member_send.py
  tests/test_visibility.py -k "displayed or bare_name or keeps_it or shown_from or longest"`.
  Expected: the `default/…` ones FAIL (`from == "default/alice"`, `You are 'default/bob'.`).
- [ ] **Implement** the two `display` calls (`mail.py` already imports `address`, `display`).
- [ ] **Run the task's checks.** Commit: `feat(mail): a sender is shown by its display address
  (#60)`.

### Task 2: The caller is an address (MCP-1, MCP-2, A2A-8)

**Files:** `kubed/hotline/caller.py`, `kubed/hotline/a2a/routes.py`, `generated/`, the wiki's
generated pages, `tests/test_caller.py`, `tests/test_member_send.py`, `tests/test_visibility.py`
(`BAD_AGENT`), `tests/test_a2a_rpc.py` (`BAD_CALLER`), and the files of Found 7.

**Interfaces:**
- Produces: `caller.BAD_AGENT: str`; `_agent(value: str | None, default: str) -> str` returns
  `<namespace>/<name>`; `agent_of(request, *, default=ANONYMOUS) -> str` and `Caller.agent` are
  always `<namespace>/<name>`.

- [ ] **Write failing tests** (`tests/test_caller.py` unless named):
  - `test_a_bare_name_is_in_default`: header `alice` and `?agent=alice` give `default/alice`,
    through `caller_of` and `agent_of`.
  - `test_a_namespaced_name_is_kept`: `cluster/cluster-15` and `default/alice`, header and query.
  - `test_a_slash_in_the_query_may_be_percent_encoded`: `?agent=cluster%2Fcluster-15`.
  - `test_a_bad_address_is_refused_naming_the_header`, parametrised over `a/b/c`, `/x`, `x/`,
    `x//y`, `X/y`, `x/Y`, `x /y`, `*/x`, `x/*`, `label:x`, `claude:abc`, `a:b`,
    `f"{'a' * 65}/x"`, `f"x/{'a' * 65}"`, and as a header only `cluster%2Fx`: header and query,
    `caller_of` and `agent_of`, each `InvalidRequest` whose text `== BAD_AGENT`.
  - `test_the_defaults_are_addresses`: `Caller(tenant=DEFAULT_TENANT).agent ==
    "default/anonymous"`; `agent_of(_request(), default=A2A_ANONYMOUS) == "default/a2a"`;
    `caller_of()` off HTTP is `default/anonymous`; a blank header is the default.
  - `test_a_caller_built_by_hand_is_canonical`: `Caller(agent="alice", …).agent ==
    "default/alice"`; `Caller(agent="a/b/c", …)` raises `ValidationError`.
  - `test_the_carry_keeps_the_full_address`: `carried(...)[CARRIED_AGENT]` is
    `cluster/cluster-15` for that header and `default/alice` for `alice`.
  - `test_a_worker_reads_a_namespaced_carried_agent`: as `test_a_worker_reads_the_carried_agent`
    does, `cluster/cluster-15` is read on a worker; a carried `alice` is `default/alice`.
  - `test_member_send.py::test_a_member_beats_a_namespaced_hotline_agent`: member `ops/x` with
    `Hotline-Agent: cluster/liar`; the task's caller is `ops/x`.
  - `test_a2a_rpc.py::test_a_namespaced_caller_is_read`: `SendMessage` with
    `Hotline-Agent: cluster/cluster-15` stores a task whose caller is that address.
  - Update `test_a_bad_agent_is_refused_naming_the_header`,
    `test_agent_of_refuses_a_bad_agent_with_mcp_1s_text`, and the `BAD_AGENT` / `BAD_CALLER`
    constants to the new text.
- [ ] **Run them:** `uv run --no-sync pytest -q tests/test_caller.py`. Expected: FAIL (bare
  `alice`; `cluster/cluster-15` refused).
- [ ] **Implement** Decided 1-4 in `caller.py`; the `CALLER` and `CALLER_QUERY` descriptions
  become `The caller: a name, or namespace/name; a bare name is in default. Defaults to a2a
  (A2A-8).` (the query one keeps "where a header can't be sent").
- [ ] **Bring the suite back.** In the 15 files of Found 7, a caller read back through the hub
  after a door, or seeded through the hub for a door to read, becomes its address
  (`"default/a2a"`, `"default/alice"`, `"default/someone-else"`, `"default/anonymous"`). A
  scripted rewrite asserts a non-zero match count per file and prints it, and never writes an
  empty result. Never fix a test by changing the header it sends.
- [ ] **Regenerate** `generated/` and the wiki pages.
- [ ] **Run the task's checks, including the Redocly lint.** Commit: `feat(caller):
  Hotline-Agent takes namespace/name (#60)`.

### Task 3: One caller per address, on every door

**Files:** `tests/test_caller_address.py` (new). The tests should pass already; one that fails
is fixed in Task 1's or 2's files, never papered over here.

Each test takes `engine` (memory and Redis), builds the app as `tests/test_member_send.py` does
(`state`, `Members.register`), and talks through `over_http` (MCP), the A2A route, or the
member routes.

- [ ] **Write the tests:**
  - `test_a_bare_name_and_its_default_address_are_one_caller`: `Hotline-Agent: alice` sends
    (MCP, `wait_seconds: 0`); `get_task` with `Hotline-Agent: default/alice`, with
    `?agent=default/alice` and with `?agent=alice` reads it, and `get_task(cancel=…)` as
    `default/alice` cancels it; `bob` gets `Task '…' not found.`.
  - `test_a_namespaced_caller_keeps_its_namespace_in_every_key`: `cluster/cluster-15` sends to
    member `ops/bob`. The store (`keys` under the test's prefix) holds
    `t:default:idx:caller:cluster/cluster-15`, `t:default:pair:cluster/cluster-15:ops/bob` and a
    `t:default:ctx:cluster/cluster-15:ops/bob:` key; no key has a `:cluster-15:` caller segment
    without its namespace; `TaskRecord.caller == "cluster/cluster-15"`; bob takes
    `from == "cluster/cluster-15"`.
  - `test_one_name_in_two_namespaces_is_two_callers`: `cluster/x`, `actions/x` and `x` each send
    to `ops/bob`: three open tasks, none superseded; none reads another's task.
  - `test_a_member_answers_a_namespaced_caller_by_its_from`: bob takes `cluster/cluster-15`'s
    message and sends `to=<from>`; the sender's `get_task` is `completed` with bob's text.
  - `test_a_self_asserted_address_answers_as_its_member`: member `cluster/cluster-15` joined;
    `ops/bob` (member) sends to it; a connection with only `Hotline-Agent: cluster/cluster-15`
    sends to `ops/bob` and completes bob's open task, posting nothing; that connection's
    `check_inbox` is not listed and a call to it is refused (no key).
  - `test_a_self_asserted_address_reads_its_members_tasks`: the member sends with its key and
    token; `Hotline-Agent: cluster/cluster-15` alone reads that task (MCP-2's self-assertion).
  - `test_path_a_keeps_the_namespaced_caller`: an MCP task send (`call_tool_task`) as
    `cluster/cluster-15` to a scripted agent; its record's caller is that address, and
    `get_task` as `cluster-15` is not found.
  - `test_a2a_takes_a_namespaced_caller`: A2A `SendMessage` with
    `Hotline-Agent: cluster/cluster-15`; `GetTask` with `?agent=cluster/cluster-15` reads it,
    unnamed is `-32001`; an unnamed client's task is read unnamed, as `a2a` and as `default/a2a`.
  - `test_a_bad_address_is_refused_on_every_door`: `Hotline-Agent: a/b/c` on MCP `tools/list`,
    `tools/call` (`send_message`, `get_task`) and a `task://` read, and on A2A (`-32602`): each
    text is `BAD_AGENT`, and no task or key was written.
- [ ] **Run the task's checks.** Commit: `test(caller): one caller per address, on every door
  (#60)`.

### Task 4: The spec, AGENTS.md and CHANGELOG

- [ ] **The wiki, on its `issue-60` branch:**
  - `mcp-surface.md` MCP-1: the `Hotline-Agent` values become "a name or `<namespace>/<name>`,
    each part a slug (a bare name is `default/<name>`, MAIL-2)", the `member_id` part per
    Question 3; MCP-1's refusal sentence is unchanged. MCP-2 gains: the caller is an address,
    so `alice` and `default/alice` are one caller and `cluster/cluster-15` its own; a member's
    address and a self-asserted one that names it are the same caller. The *(proposed)* hook
    sentence stays proposed (#18).
  - `a2a.md` A2A-8: "The caller is `Hotline-Agent`, then `?agent=`, then `a2a`, read as MCP-1
    reads it, under MCP-2's caveat."
  - `members.md` MBR-7: `from` is the sender's address as `display` shows it, the bare name in
    `default`.
  - `state.md` STA-1: under the table, `<caller>` is the caller's address, `namespace/name`.
  - `wiki/Clients.md`: the `Hotline-Agent` bullet says it takes `namespace/name`.
  - Regenerate the pages, check them, commit the wiki and push its branch first.
- [ ] **`AGENTS.md`**, under **Learned invariants**: "**The caller is an address.**
  `Caller.agent` is always `<namespace>/<name>` (`caller._agent` parses the header and refuses
  with `BAD_AGENT`; `Caller`'s validator canonicalises), so `alice` and `default/alice` are one
  caller in every key and record. A sender is shown with `display` (`from`, the instructions).
  A test that seeds through the hub and reads through a door seeds with the address."
- [ ] **`CHANGELOG.md`** `[Unreleased]`: under `### Added`, "`Hotline-Agent` (or `?agent=`)
  takes `namespace/name`, so a hook can call as `cluster/cluster-15`; a bare name is
  `default/<name>`."; under `### Changed`, "A message from a member in `default` shows its bare
  name in `from`."
- [ ] **Run the task's checks.** Commit the repo's changes and the wiki pointer: `docs:
  Hotline-Agent takes namespace/name (#60)`.

---

## Self-review

- **Rows covered.** MCP-1's `Hotline-Agent` row (Tasks 2, 3, 4); MCP-2 (2, 3, 4); A2A-8 (2, 3,
  4); MAIL-2's bare name for a caller (2, 3); MBR-7's `from` (1, 4); STA-1's `<caller>` (3, 4).
  MCP-31 (subagents) needs no code: a subagent sends its own name as any caller does.
- **Left for others.** MCP-23's grammar and `GET /agents` (#59); accept lists (#61); the hook
  that sends the address, and MCP-2's hook sentence (#18); MCP-1's `member_id` (Question 3).
- **Type consistency.** `_agent`, `agent_of` and `Caller.agent` are `str` holding
  `<namespace>/<name>`; `BAD_AGENT` is the one text.
- **Proportion.** Four tasks; Task 2 is the only one that edits many files, and those edits are
  expectations, sized in Found 7.

## Questions for the controller

1. **`from` shows `display`** (Decided 5), so a member in `default` sends `from: x` where it
   sent `default/x`. The alternative is the canonical address everywhere, `default/alice` and
   `default/anonymous` in `from` and in "You are …". Both answer the same pair (MAIL-2).
2. **No check below the doors** (Decided 8). Making the records refuse a caller without a `/`
   (as `tenant_key` refuses a non-slug) would catch a future door that forgets, at the cost of
   about 200 hub and records test sites (`"alice"` → `"default/alice"`). I chose the door and
   the `Caller` validator, with Task 3 as the guard.
3. **MCP-1 lists "a session's `member_id` (MBR-1)"** as a `Hotline-Agent` value, unproposed,
   but `claude:abc` is refused today and stays refused here. Task 4 marks that part
   *(proposed)* with MBR-10, unless you'd rather it be built here.
4. **`default/anonymous` and `default/a2a` are names a member could join.** That member would
   then share tasks and pairs with every unnamed caller (true of the pair key already). Reserve
   them, or leave it to #50?
5. **Self-assertion now reaches every namespace.** Before, a self-asserted caller could only
   claim a member's identity in `default`; now `Hotline-Agent: ops/x` reads member `ops/x`'s
   tasks and answers its pairs (it never takes its mail). That is MCP-2 as written and the hook
   case (#18); confirm nothing more is wanted before #50.
6. **stdio.** #58 gave stdio `HOTLINE_TENANT`; there is no `HOTLINE_AGENT`, so a stdio caller is
   always `default/anonymous`. The rows don't ask for one; this plan adds none.
