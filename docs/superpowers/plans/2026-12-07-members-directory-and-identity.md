# Members' Directory and Identity Implementation Plan

> **History.** Built members: join, register, heartbeat, leave, the roster and labels. SHIPPED in
> PR #49 (kubed-io/hotline#14). Its requirements are MBR-1 to MBR-3, MBR-15 to MBR-22, MAIL-1,
> MAIL-15 and A2A-19's `labels` and `presence` in the wiki spec. A "peer" in its text is a member,
> and its `undelivered_ttl` is `members.message_ttl` (see
> `docs/superpowers/plans/2026-12-08-messages-not-replies.md`). **Do not execute: this plan is
> history.**

**Goal:** Close #14, Part 1 of Epic 2 (#9). A live session or a runner turn can join Hotline's pool under `<namespace>/<name>`, hold that name with a token, stay present by heartbeat, leave, and be found in `GET /agents`, `list_agents` and its Agent Card by namespace and label.

**Architecture:**
- **Two layers over kubed-mcp's `Store`.** `MemberRecords` (`hub/member_records.py`) is the only module that builds a member key or reads a member TTL. `Members` (`hub/members.py`) holds the rules: names, tokens, presence, binding. Neither knows HTTP.
- **Three doors, one service.** The `/members/*` routes and `hotline member`, in HTTP mode and in direct-store mode (MBR-19), all call `Members`, so they cannot disagree. `Directory` reads `Members` to list members beside the configured agents.
- **Nothing else is built.** Boxes, mail, wakes, the bus, hooks and A2A for members are #15 to #23. This plan leaves each one a named seam and no code.

**Tech Stack:**
- Python ≥ 3.11 and `kubed-mcp[tasks,store]>=0.10.2,<0.11` (`Store`, `Component`, `mcp.route`, `Cli`).
- pydantic for every request and record, `httpx2` for the CLI's HTTP mode, and `argparse` for the `member` command.
- Tests: pytest with pytest-asyncio, the `engine` and `racy` fixtures, `tests/served.py`, and `a2a-sdk>=1.4,<2`.

**Spec:** #14 and Epic #9 (`.superpowers/sdd/issue-14/inputs.md`). The rows are `wiki/superpowers/specs/members.md` MBR-1, MBR-2, MBR-3 (register, heartbeat and `DELETE` only), MBR-15 to MBR-22; `wiki/superpowers/specs/config.md` CFG-13; the member half of `wiki/superpowers/specs/mail.md` MAIL-1; and the rows they lean on: A2A-19, MAIL-8 (only that its state is absent for now), MAIL-15's join half, HTTP-2's `label`. The design is `wiki/superpowers/plans/2026-12-04-mail-and-wake-design.md` (Dr K's answers in §7) on top of `2026-12-03-hotline-design.md` §9. This plan writes no spec file, following the earlier plans. It amends rows on the wiki's `issue-14` branch (Task 8), where each row it fully builds loses *(proposed)*. What it adds to the rows is marked **Found** (read in the code or in kubed-mcp 0.10.2) or **Decided** (a choice the rows left open).

## Global Constraints

- Python 3.11 floor, no 3.12+ syntax. FastMCP and MCP names come through `kubed.mcp`; no private kubed-mcp import (`_container`, `_config`, `_Route`) in production code or in tests.
- `kubed/` has no `__init__.py`. Every new package is listed in `[tool.setuptools].packages`; this plan adds none, because every new module sits in a package already listed.
- **Components are the only wiring.** The new `MembersComponent` goes in `main.components()` before `TasksComponent`, its `__init__` does nothing, and what it registers is imported inside `register`, so `hotline schema` loads no FastMCP.
- **Front doors hold no rules.** A route, the CLI and a tool translate their wire to `Registration`, `Heartbeat` or a key, call `Members` or `Hub`, and translate the answer. A refusal is a `domain.HotlineError` subclass.
- **Records live in `hub/records.py` and `hub/member_records.py`.** Only they build a key or read a TTL. Every write is a `Store.update` (a leave's presence is a `Store.delete`), and no module calls `Store.keys()`.
- A member's address is canonicalised only through `config.address()`/`canonical()` and shown only through `display()`. Records and keys hold `<namespace>/<name>`.
- `member_token` is never stored, logged, echoed in a refusal, or put in an exception text; only its SHA-256 is stored, and it is compared with `hmac.compare_digest`. No refusal quotes a namespace, name, label, key or token the client sent.
- Labels are a string map and **never credentials** (MBR-18): they are shown in `GET /agents`, `list_agents` and the card.
- Public repository hygiene: examples and tests use `example.com` and invented names, never a homelab hostname.
- A change to the config, a route, a tool's output or a docstring regenerates `generated/` (`python -m kubed.mcp.generate kubed.hotline.main:create_app --write`) and the wiki's generated pages (`python scripts/generate_wiki.py`) in the same task.
- **Every task ends with these passing:** `ruff check .`, `pytest` (with `HOTLINE_TEST_REDIS_HOST=127.0.0.1 HOTLINE_TEST_REDIS_PORT=6379` when a Redis is at hand; CI always runs Redis), `python scripts/generate_wiki.py --check`, and `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`. After Task 6 also `npx --yes @redocly/cli@2 lint --config redocly.yaml generated/openapi.yaml`.
- A test never serves: it loads with `create_app({...})` and calls the ASGI app in process (`httpx2.ASGITransport`), or calls `cli([...], environ)` for `member` (which never serves). Every bounded wait is `asyncio.timeout(...)`.

## Design

### Scope

- **In:** MBR-1, MBR-2, MBR-3 (register, heartbeat, `DELETE`), MBR-15 to MBR-22, CFG-13, MAIL-1's member half, A2A-19 (labels and presence), HTTP-2's `label`, and MAIL-15's join half.
- **Out, and the seam each leaves:**

  | Later | Seam in this plan |
  |---|---|
  | #15 boxes (MAIL-3 to MAIL-6, MBR-3's `inbox/*` and `reply`) | `MemberRecord.member_key` is the key a box will use (MAIL-6); `Hub._refuse_member` is the one place a send to a member is refused, and #15 replaces it; `MembersSettings.mailbox` and `undelivered_ttl` are parsed now |
  | #16 wakes, #17 the bus (MAIL-7 to MAIL-10, MAIL-16 to MAIL-19) | `MembersSettings.namespaces[].wake` is parsed and unused; `Members.register` and `Members.leave` are the two places a presence starts and ends, where the `lapse:` timer and the wake will hang; `GET /agents?wake=` is not declared |
  | #18, #20 hooks, #19 the plugin mod | `Heartbeat.member_id` is the bind a `SessionStart` hook calls (MBR-16); `Registration` is what a self-registering hook sends |
  | #21 A2A for members | a member's card is served; its interface URL is the namespaced `/a2a`, which refuses a send through `Hub._refuse_member`; `Hotline-Agents` selection (`Directory.select`) stays configured-only |

### Found

- **A `kubed.mcp` command cannot take its own arguments (0.10.2).** `Command` has three stages. `compose` refuses any argument ("takes no arguments"). `load` and `build` hand every argument to the config loader, where an unknown flag (`--namespace`) and a bare word (`join`) are config errors; a bare `--` doesn't help, as every token after it is a counted positional. Checked: `cli(["check", "--namespace", "x"], {})` exits 2 with "no item takes this flag". So `hotline member join --namespace …` cannot be a `Command` the `Cli` runs.
- **A command can still load the config without argv.** `load_config(components=components(), argv=[], environ=env)` loads from env alone, `build(loaded)` builds the server, and `await mcp.resolve(Store)` works with no lifespan on the memory and the Redis engine (the `engine` fixture already relies on it). That is what direct-store mode (MBR-19) uses.
- **MBR-3 lists both `name?` and `alias?` for `register`, and MBR-1 says a registered member's name *is* its alias.** The two fields name one thing for two kinds of caller.
- **`Directory.cards(status="all")` is what A2A-6's default agent counts** (`A2A.default_agent`). With members in the directory, "the sole configured agent" would stop being sole. The count must stay over configured agents.
- **`Directory.card` and `require` sit on every send's path,** and today they are in-memory. Listing every member for each send would add three store round trips to every message to a configured agent.
- **MAIL-15 says a configured agent's name can't be joined (`409`), but the row is in #15's list.** Its join half has to be here, because the join is here.
- **Epic 2's `hotline member` works before any server runs,** so `hotline --help` must still list it; `Cli`'s help lists only registered commands.

### Decided

**Identity (MBR-1, MBR-21, MBR-22)**
- `member_key` is `mbr_` and 32 hex digits (`new_id("mbr")`), minted once for a record and never changed. `member_token` is `mtk_` and `secrets.token_urlsafe(32)`, returned once, and only its SHA-256 hex is stored (`MemberRecord.token_hash`).
- The token travels in the header `Hotline-Member-Token`, never `Authorization`, which belongs to the gateway (MBR-22's "who may join is the gateway's decision"). A missing, wrong or superseded token is `403`; an unknown or expired `member_key` is `404`.
- **Every register and every join mints a new token and returns it.** A session that registers again with the same `member_id` (a resume) keeps its `member_key` and gets a fresh token; the earlier holder gets `403`. A join to a held name keeps the holder's `member_key` (so mail waiting for it stays reachable, MAIL-6), replaces its labels, clears its `member_id` (a binding belongs to the replaced session), and mints a new token (MBR-22).
- `address` in every answer, in `HOTLINE_MEMBER`, and in the record is `namespace/name`, even in `default`. Messages show `display()`.

**Register and join (MBR-3, MBR-20)**
- `POST /members/register` takes `Registration`. Without `member_id` it is a join: `name` is required, `alias` is refused. With `member_id` it is a session registering itself: `alias` is optional, `name` is refused. A `member_id` is `<harness>:<session id>`, starts with the body's `harness` and a colon, and holds no whitespace or control character, at most 200 characters.
- **A registered member's name is derived by the server:** the given `alias`, else the record's current name on a re-register, else `slug(title)`, else `<harness>-<namespace>-<4 hex>`. The 4 hex are a slice of the member key. A derived name that is taken gets the next slice of the key appended (`-<4 hex>`) until free; an explicit `alias` that another member holds is `409`. A heartbeat never renames; an explicit `alias` on a re-register does, and releases the old name.
- A name is slug-valid under `backends.base.SLUG` (at most 64 characters, so `slug(title)` is truncated to 64 and trimmed of hyphens). A title slugging to nothing falls back to the `<harness>-…` form.
- **A name a configured agent holds is `409`, enabled or not** (MAIL-15's join half). A `member_id` already bound to another record's key is not a conflict: it is the same session, so the record under it is the one updated.
- `status` a member reports is `online` or `busy`; `offline` is Hotline's alone and is `400` if sent. A card's status is `offline` unless the presence key is alive, else the record's `status`.
- `title` is at most 200 characters, no control characters, default empty. A card's `title` is the record's, else its name; its description is `A live <harness> session.` (`A live session.` with no harness); its one skill is `{id: "mail", name: <title>, description: <description>}`; its capabilities are `streaming: false, multi_turn: true, approvals: false, push_notifications: false`.
- **Labels (MBR-18):** at most 32 keys; a key matches `^[A-Za-z0-9][A-Za-z0-9._/-]{0,62}$`; a value is a string of at most 256 characters with no control character. A join or register **replaces** the label map; it never merges.

**Presence and record TTLs (MBR-2)**
- Two store values per member: `member:<key>`, the record, and `presence:<key>`, a value with the TTL `members.join_ttl` after a join and `members.ttl` after a register or a heartbeat. Presence absent is `offline`. The record's TTL is `max(ttl, join_ttl) + undelivered_ttl`, written again by every register, join, heartbeat and leave, so a record outlives its presence by `undelivered_ttl` (MAIL-4's "keeps its record") and an offline member stays in the directory that long.
- Name and id claims, `name:<namespace>/<name>` and `mid:<member_id>`, hold the key and share the record's TTL. The roster is `idx:members`, a list of keys newest first, capped at 1000 (`MEMBER_INDEX_MAX`); a write that adds a key drops the keys whose records are gone, as `TaskRecords._prepend` does.
- **A heartbeat on a lapsed presence revives it** while the record lives: a long-idle session coming back is present again. A heartbeat on an expired record is `404`.
- **`DELETE` leaves.** It deletes the presence, sets `left: true` on the record, and keeps the token valid for `DELETE` alone, so a second leave (SessionEnd, then the job's own) is `204` and idempotent. Any other route on a left member is `403`. A join or register clears `left`.
- **Binding (MBR-16):** a heartbeat may carry `member_id`. On a joined member (a record made by a join) it sets the record's `member_id` and claims `mid:<member_id>` (`409` if another record holds it); a different `member_id` replaces the earlier. On a self-registered member a `member_id` that differs from its own is `400`.

**Config (CFG-13)**
- `members` is built whole, as the row writes it, including `namespaces[].mailbox` and `.wake`, which nothing reads until #15 and #16. **`webhook.timeout` has no default in the row; Decided: `10` seconds, `float > 0`** (a wake webhook is a quick POST, unlike a backend's 300).
- `undelivered_ttl < hub.task_ttl` is a check on the root section (`HotlineConfig`), which sees both, and quotes no value: "members.undelivered_ttl must be less than hub.task_ttl".

**The CLI (MBR-15, MBR-17, MBR-19, MBR-21)**
- **`main.cli` becomes a thin dispatcher, not a `Cli`.** `hotline member …` goes to `member_cli.run`; everything else to the kubed-mcp `Cli`, unchanged. A `member` `Command` is registered on that `Cli` for `--help` alone (its `fn` prints the member usage), so the help lists it. This is the one door in front of `Cli`; if kubed-mcp later lets a command take its own arguments (an upstream ask, never stood in for here beyond this dispatcher), the dispatcher goes.
- **Environment:** `HOTLINE_URL` (HTTP mode), `HOTLINE_TOKEN` (sent as `Authorization: Bearer …` to the gateway when set, **a question for Dr K below**), `HOTLINE_NAMESPACE`, `HOTLINE_MEMBER`, `HOTLINE_MEMBER_KEY`, `HOTLINE_MEMBER_TOKEN`. `heartbeat` and `leave` read the key and token from the environment only, never from a flag, so a token is never on a command line.
- **Direct-store mode** runs when `HOTLINE_URL` is unset and `STORE_ENGINE=redis` (with `REDIS_HOST`): it loads the config from the environment and calls `Members` itself. With neither, the command exits 1 naming both settings. A memory store is refused: its members would live in a process that exits (MAIL-14).
- **Output.** `join` always prints `HOTLINE_MEMBER=<ns>/<name>`. With `--env-file PATH` it appends `HOTLINE_MEMBER`, `HOTLINE_MEMBER_KEY` and `HOTLINE_MEMBER_TOKEN` to the file (created `0600`) and prints no key or token. Without `--env-file` it also prints the key and token lines, so a caller can capture them; this departs from MBR-15's "prints HOTLINE_MEMBER" only to keep a token out of a CI log when a file is given.
- **`--namespace`** defaults to `HOTLINE_NAMESPACE`, else the workspace's repository name (MAIL-1). `workspace_namespace(cwd, environ)` reads `git remote get-url origin` (else the first remote), takes the last path segment without `.git`, else the working directory's name, and slugs it (lowercase, runs of non-alphanumerics to `-`, trimmed, at most 64 characters, `default` if nothing is left).
- **Exit codes:** 0 done; 1 refused or unreachable (the text names the cause, never the token or the URL's userinfo); 2 usage. A `403` says "the member's token is not current: its name may have been taken over".

**Directory and filters (MBR-18, HTTP-2)**
- `Directory.cards` lists members after the configured agents, newest registration first. `Directory.card` and `require` look a configured agent up in memory first and a member by its `name:` claim second. A `Hotline-Agents` scope with items reaches configured agents only (`select` is unchanged); that is #21's to widen.
- `GET /agents?label=KEY=VALUE` is repeatable; every pair must match, split on the first `=`. A pair with no `=` or an empty key is `400`. A configured agent has no labels, so any `label` filter excludes it. **`wake` is not declared** until #16.
- `AgentView` and the domain `AgentCard` gain `labels: dict[str, str]` (empty for a configured agent). `list_agents` shows members and their labels with no new argument.
- **A send to a member is refused** in `Hub._refuse_member` as `InvalidRequest("'<agent>' is a member, and mail to members isn't served yet.")` until #15 replaces it. A2A and MCP both reach it through `Hub.accept`.

**The card (A2A-19)**
- A member's card declares `capabilities.extensions = [{uri: "https://github.com/kubed-io/hotline/wiki/Mail", required: false, params: {labels, presence}}]`, `presence` being `online` or `offline`. `waiting` and `wake` are omitted, not zero, until #15 and #16 know them. A configured agent's card declares no extension.

## File Structure

| File | Responsibility |
|---|---|
| `kubed/hotline/config.py` (modify) | `MembersSettings` and its namespace, wake and webhook models; the root's `undelivered_ttl` check |
| `kubed/hotline/domain/members.py` (create) | `Registration`, `Heartbeat`, `MemberRecord`, `Joined`, the label and name rules, token helpers |
| `kubed/hotline/domain/errors.py` (modify) | `MemberNotFound`, `MemberForbidden`, `NameTaken` |
| `kubed/hotline/domain/cards.py` (modify) | `AgentCard.labels` |
| `kubed/hotline/hub/member_records.py` (create) | `MemberRecords`: keys, claims, presence, index, record CAS |
| `kubed/hotline/hub/members.py` (create) | `Members` and `Member`: register, heartbeat, leave, find, roster |
| `kubed/hotline/hub/directory.py` (modify) | members' cards, the label filter, `card` and `require` order |
| `kubed/hotline/hub/hub.py` (modify) | `Hub._refuse_member` |
| `kubed/hotline/views.py` (modify) | `AgentView.labels` |
| `kubed/hotline/a2a/wire.py`, `a2a/mapping.py` (modify) | the Mail extension on a member's card |
| `kubed/hotline/http/routes.py` (modify) | the `label` filter on `/agents` |
| `kubed/hotline/http/members.py` (create) | the three `/members/*` routes |
| `kubed/hotline/components.py`, `main.py` (modify) | `MembersComponent`; the `cli` dispatcher |
| `kubed/hotline/workspace.py` (create) | `workspace_namespace` (MAIL-1) |
| `kubed/hotline/member_cli.py` (create) | `hotline member join`, `heartbeat`, `leave` |
| `tests/test_members_config.py`, `test_members_records.py`, `test_members.py`, `test_members_directory.py`, `test_members_card.py`, `test_members_routes.py`, `test_member_cli.py`, `test_workspace.py` (create) | one per task |
| `tests/conftest.py` (modify) | the `members` fixture |
| `AGENTS.md`, `CHANGELOG.md`, `examples/config.yaml`, `generated/*` (modify) | Tasks 1, 6 and 8 |

## Review Focus

1. **A second `leave`, from SessionEnd then the job's own hook.** The second is `204` and changes nothing; any other call on a left member is `403` (Task 3, Task 6: `test_a_second_leave_is_a_204`).
2. **Two joins race for one name.** Exactly one `member_key` exists for it, the later token wins, and the earlier token gets `403` (Task 2: `test_two_joins_of_one_name_make_one_key`, on `racy`).
3. **Bad input is `400`, never `500`:** a name with capitals, a slash or 65 characters; a label key or value out of bounds; a `member_id` with a space; `status: offline`; an unknown body field (Task 3 and Task 6: `test_a_bad_registration_is_a_400_that_quotes_nothing`).
4. **A malformed `label` filter:** `label=x` (no `=`), `label==v` (empty key), and a value holding `=` (`label=a=b=c` is key `a`, value `b=c`) (Task 4: `test_label_filter_pairs`).
5. **The store fails under a member route.** `StoreConflict` and `StoreUnavailable` are `503` with a fixed text that names no key, host or token (Task 6: `test_a_store_failure_is_a_503_with_a_fixed_text`).

---

### Task 1: The `members` config section (CFG-13)

**Files:**
- Modify: `kubed/hotline/config.py`, `kubed/hotline/components.py` (the `MembersComponent` shell), `kubed/hotline/main.py`, `examples/config.yaml`, `generated/config.schema.json`
- Test: `tests/test_members_config.py`; `tests/test_main.py` (the schema's key list gains `members`)

**Interfaces:**
- Consumes: `backends.base.AgentAuth`, `AgentUrl`, `SLUG`, `STRICT`; the `Item` and `@config` idiom of `HubSettings`.
- Produces, all in `kubed.hotline.config`:
  - `WebhookSettings(url: AgentUrl, auth: AgentAuth, timeout: float = 10)`;
  - `WakeSettings(stuck_after: int = 900, max_attempts: int = 5, webhook: WebhookSettings | None = None)`;
  - `NamespaceEntry(name: str, mailbox: Literal["registered", "open"] = "registered", wake: WakeSettings)`;
  - `MembersSettings` under `@config("members")`: `ttl=300`, `join_ttl=3600`, `undelivered_ttl=43200`, `bus_ingress=True`, `namespaces: list[NamespaceEntry]`, with the env names and flags of CFG-13;
  - `MembersComponent(Component)` with `section = MembersSettings`, in `main.components()` before `TasksComponent`. Its `register` does nothing yet.

- [ ] **Step 1: Write the failing tests** in `tests/test_members_config.py`:
  - `test_defaults`: `create_app({}).config`'s members section is `ttl 300, join_ttl 3600, undelivered_ttl 43200, bus_ingress True, namespaces []`. Read it with `await app.resolve(MembersSettings)` as `test_config.py` reads `HubSettings`.
  - `test_env_and_flags_name_every_item`: `load_config(components=components(), environ={"MEMBERS_TTL": "60", "MEMBERS_NAMESPACES": '[{"name": "ops", "mailbox": "open"}]'})` gives `ttl == 60` and a namespace with `mailbox == "open"`, `wake.stuck_after == 900`, `wake.max_attempts == 5`, `wake.webhook is None`; `--members-join-ttl 7200` and `--members-bus-ingress false` load too.
  - `test_a_namespace_must_be_a_slug_and_unique`: names `Ops`, `a/b` fail; two entries named `ops` fail the load. Assert the message holds no value (`"ops" not in str(error)`).
  - `test_undelivered_ttl_must_be_less_than_task_ttl`: `undelivered_ttl 86400` with the default `hub.task_ttl 86400` fails; the message names `members.undelivered_ttl` and `hub.task_ttl`. With `hub.task_ttl: 90000` it loads.
  - `test_a_webhook_follows_cfg_2_and_cfg_3`: `url: https://user:pw@example.com/x` fails; `auth: {type: bearer, token: {env: WAKE_TOKEN}}` with `WAKE_TOKEN` set via `monkeypatch.setenv` resolves (the value is a `SecretStr`), and unset fails the load. Without `url` the entry fails.
  - `test_ttls_must_be_positive`: `ttl 0`, `join_ttl -1`, `stuck_after 0`, `max_attempts 0` each fail.
  - `test_the_example_config_loads_with_a_members_section` (already holds via `EXAMPLE`; assert the section is there).
- [ ] **Step 2: Run them.** Run `pytest tests/test_members_config.py -v`. Expected: FAIL (`MembersSettings` not defined).
- [ ] **Step 3: Implement the models** in `config.py` as in Interfaces. Each field carries `Item(default, gt=0, doc=..., env=..., arg=...)` with the CFG-13 names. `NamespaceEntry` and the webhook are `STRICT`. A `@model_validator` on `MembersSettings` rejects two entries with one name ("two namespaces are named <name>" is the only text that may quote a name, because it is the config author's own, not a client's; pydantic's `hide_input_in_errors` stays on).
- [ ] **Step 4: The cross-section check.** On `HotlineConfig` add `_undelivered_ttl_is_under_task_ttl`, an idempotent `model_validator(mode="after")` that reads `getattr(self, "members", None)` and `getattr(self, "hub", None)`, as `_default_agent_is_configured` does, and raises `ValueError("members.undelivered_ttl must be less than hub.task_ttl")`.
- [ ] **Step 5: `MembersComponent` shell** in `components.py` (`section = MembersSettings`, `register` is `pass` with a comment naming Task 3) and in `main.components()` before `TasksComponent`.
- [ ] **Step 6: Example and generated files.** Add a commented `members:` block to `examples/config.yaml` (an `ops` namespace with `mailbox: open` and a `wake.webhook` to `https://wake.example.com/hook` with `auth: {type: bearer, token: {env: WAKE_TOKEN}}`; keep it a block that loads). Run `python -m kubed.mcp.generate kubed.hotline.main:create_app --write` and `python scripts/generate_wiki.py`.
- [ ] **Step 7: Run** `pytest tests/test_members_config.py tests/test_main.py tests/test_config.py -v`, then the full checks. Expected: PASS.
- [ ] **Step 8: Commit.**

```bash
git add kubed/hotline/config.py kubed/hotline/components.py kubed/hotline/main.py examples/config.yaml generated tests/test_members_config.py tests/test_main.py
git commit -m "feat(members): the members config section (CFG-13)"
```

### Task 2: Identity and the member records (MBR-1, MBR-2, MBR-21)

**Files:**
- Create: `kubed/hotline/domain/members.py`, `kubed/hotline/hub/member_records.py`
- Modify: `kubed/hotline/domain/__init__.py`, `kubed/hotline/domain/errors.py`, `kubed/hotline/hub/__init__.py`, `tests/conftest.py`
- Test: `tests/test_members_records.py`

**Interfaces:**
- Consumes: `MembersSettings` (Task 1), `Store`, `new_id`, `utc_now`, `backends.base.SLUG`.
- Produces, in `kubed.hotline.domain`:
  - `MemberStatus = Literal["online", "busy"]`;
  - `MemberRecord`: `member_key: str`, `namespace: str`, `name: str`, `member_id: str | None`, `harness: str | None`, `joined: bool`, `left: bool`, `title: str`, `status: MemberStatus`, `labels: dict[str, str]`, `token_hash: str`, `created_at: str`, `updated_at: str`;
  - `Joined(member_key: str, member_token: str, address: str)`;
  - `new_token() -> str` and `hash_token(token: str) -> str` (SHA-256 hex), `token_matches(record: MemberRecord, token: str | None) -> bool` (constant time; False for None);
  - `MemberNotFound`, `MemberForbidden`, `NameTaken` (`HotlineError` subclasses, in `errors.py`).
- Produces, in `kubed.hotline.hub.member_records`, `MemberRecords(store: Store, settings: MembersSettings)` with:
  - `async get(key: str) -> MemberRecord | None` and `async get_many(keys: list[str]) -> list[MemberRecord | None]`;
  - `async key_of(namespace: str, name: str) -> str | None` and `async key_of_member_id(member_id: str) -> str | None`;
  - `async claim_name(namespace: str, name: str, key: str, *, takeover: bool) -> str`: writes the claim when none exists and returns the key that holds it afterwards; with `takeover=False` and another key holding it, returns that other key and writes nothing; with `takeover=True` it returns the existing holder's key too (the caller then reuses it);
  - `async release_name(namespace: str, name: str, key: str) -> None`: deletes the claim only while it holds `key`;
  - `async claim_member_id(member_id: str, key: str) -> str` and `async release_member_id(member_id: str, key: str) -> None`, the same for ids;
  - `async write(record: MemberRecord) -> MemberRecord`: creates or replaces `member:<key>`, TTL as in Design;
  - `async update(key: str, change: Callable[[MemberRecord], MemberRecord | None]) -> MemberRecord | None`: a compare-and-set as `TaskRecords.update` is (`None` from `change` keeps the record; `None` result when there is none; `updated_at` set);
  - `async set_presence(key: str, ttl: int) -> None`, `async drop_presence(key: str) -> None`, `async present(keys: list[str]) -> list[bool]`;
  - `async index(key: str) -> None` (adds `key` first, drops dead ones, caps at `MEMBER_INDEX_MAX = 1000`) and `async listing() -> list[str]`.

- [ ] **Step 1: Write the failing tests** in `tests/test_members_records.py`, on the `engine` fixture (add a `members` fixture to `conftest.py` that builds `create_app({**engine, "members": settings, "backends": BACKENDS, "agents": AGENTS})` and resolves `MemberRecords`):
  - `test_write_get_and_ttl`: a written record reads back equal; its store TTL is `max(ttl, join_ttl) + undelivered_ttl` (read with the `asked` spy or the engine's TTL as `test_records.py` does for tasks).
  - `test_presence_lapses_and_the_record_stays`: `set_presence(key, 1)`, then `present([key]) == [True]`; after the TTL passes (use ttl 1 and `asyncio.sleep(1.2)` under `asyncio.timeout`) it is `[False]` and `get(key)` still returns the record.
  - `test_claim_name_gives_one_key`: two `claim_name("ops", "a", k1/k2, takeover=False)` return `k1` both times; `release_name` with `k2` deletes nothing, with `k1` deletes it.
  - `test_two_joins_of_one_name_make_one_key` on `racy`: `asyncio.gather` of 20 `claim_name("ops", "a", new_id("mbr"), takeover=True)` all return one key, and `key_of("ops", "a")` is that key.
  - `test_claim_member_id_is_one_holder_too`, the same for ids.
  - `test_update_is_a_compare_and_set` on `racy`: 20 concurrent updates each appending to `labels` lose none.
  - `test_the_index_adds_first_drops_dead_and_caps`: index three keys with records, delete one record, index a fourth: `listing()` is the fourth then the live two; with the cap set to 3 (monkeypatch `MEMBER_INDEX_MAX`) the oldest falls off.
  - `test_token_helpers`: `hash_token` is stable and 64 hex; `token_matches` is False for `None`, `""` and a wrong token, True for the right; `new_token()` values differ and start with `mtk_`.
  - `test_no_module_lists_keys`: reuse `test_records.py`'s grep-style guard if one exists; else assert `"keys(" not in` the source of `member_records.py`.
- [ ] **Step 2: Run** `pytest tests/test_members_records.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `domain/members.py` and the three errors.** `MemberRecord` is `STRICT`. Export from `domain/__init__.py`. `hash_token`, `new_token`, `token_matches` are pure.
- [ ] **Step 4: Implement `MemberRecords`.** Key builders `member_key_of(key) -> "member:<key>"`, `presence_key`, `name_key(namespace, name) -> "name:<ns>/<name>"`, `member_id_key`, and `INDEX = "idx:members"` are module functions. A claim is a `Store.update(create=True)` whose function writes `{"key": key}` when the value is `None`, else `Store.KEEP`, recording what it saw in a list (the `claim_context` pattern), and the method returns the key in the stored value. Every TTL is read from `settings` here and nowhere else.
- [ ] **Step 5: Export** `MemberRecords` from `hub/__init__.py`. Run the tests. Expected: PASS.
- [ ] **Step 6: Commit.**

```bash
git add kubed/hotline/domain kubed/hotline/hub/member_records.py kubed/hotline/hub/__init__.py tests/conftest.py tests/test_members_records.py
git commit -m "feat(members): the member records, claims, presence and the roster index"
```

### Task 3: The `Members` service (MBR-1, MBR-2, MBR-15 to MBR-17, MBR-20 to MBR-22, MAIL-15)

**Files:**
- Modify: `kubed/hotline/domain/members.py` (the request models), `kubed/hotline/components.py` (`MembersComponent.register`)
- Create: `kubed/hotline/hub/members.py`
- Modify: `kubed/hotline/hub/__init__.py`
- Test: `tests/test_members.py`

**Interfaces:**
- Consumes: Task 2's `MemberRecords`, `Joined`, the errors; `MembersSettings`; `BackendRegistry.agents` (each entry has `namespace` and `name`).
- Produces, in `kubed.hotline.domain`:
  - `Registration` (`STRICT`, `hide_input_in_errors`): `member_id: str | None = None`, `harness: str | None = None`, `namespace: str`, `name: str | None = None`, `alias: str | None = None`, `title: str = ""`, `status: MemberStatus = "online"`, `labels: dict[str, str] = {}`. Its validators hold every rule of "Register and join" and "Labels" in Design, with fixed texts (`"name is required for a join"`, `"alias is for a registering session; a join takes name"`, `"labels hold at most 32 keys"`, …) that quote no value. `harness` is required when `member_id` is given and, when given, matches `^[a-z][a-z0-9-]{0,31}$`.
  - `Heartbeat` (`STRICT`): `title: str | None = None`, `status: MemberStatus | None = None`, `member_id: str | None = None`.
- Produces, in `kubed.hotline.hub.members`:
  - `Member` (frozen dataclass): `record: MemberRecord`, `online: bool`;
  - `Members(records: MemberRecords, settings: MembersSettings, backends: BackendRegistry)` with
    - `async register(reg: Registration) -> Joined` (a join when `reg.member_id is None`);
    - `async heartbeat(key: str, token: str | None, change: Heartbeat) -> None`;
    - `async leave(key: str, token: str | None) -> None`;
    - `async find(namespace: str, name: str) -> Member | None`;
    - `async roster() -> list[Member]`, newest first, dead keys skipped.
  - Refusals: `MemberNotFound` (no record), `MemberForbidden` (bad token; a left member on anything but `leave`), `NameTaken` (a configured agent's name; an explicit alias another member holds), `InvalidRequest` (a `member_id` that differs from a self-registered member's own).
- `MembersComponent.register` gives the container `mcp.singleton(MemberRecords)`, `mcp.singleton(Members)`.

- [ ] **Step 1: Write the failing tests** in `tests/test_members.py` (the `members` fixture, extended to resolve `Members`):
  - Registration rules, each `pytest.raises(ValidationError)` with `"secret" not in str(error)` where a value is fed: `test_a_bad_registration_is_refused_without_quoting` over: join without `name`; join with `alias`; register with `name`; a name `Ops`, `a/b`, 65 characters; a namespace with a capital; `member_id` `claude:a b`, `agy:x` with `harness="claude"`, 201 characters; 33 labels; a label key `-x`, a value of 257 characters, a value with `\n`; `status: "offline"`; an unknown field; a title with `\x07`.
  - `test_join_holds_a_name_and_returns_credentials`: `register(Registration(namespace="selenium-flow", name="code-245", labels={"role": "code", "number": "245"}))` returns `Joined` with `address == "selenium-flow/code-245"`, a key `mbr_…`, a token `mtk_…`; `find` shows `online`, status `online`, labels as given, `joined True`; the record holds no plain token (`token not in record.model_dump_json()`).
  - `test_a_join_first_ttl_is_join_ttl_then_ttl` with `members: {ttl: 5, join_ttl: 50}`: presence TTL after the join is about 50, after a heartbeat about 5 (read through the `asked` spy or the store).
  - `test_a_join_to_a_held_name_takes_it_over`: a second join keeps `member_key`, returns a new token, replaces (not merges) the labels, clears `member_id`; the first token's heartbeat is `MemberForbidden`, the second's succeeds.
  - `test_register_derives_a_name`: given `title="Fix the login bug!"` the name is `fix-the-login-bug`; with no title it is `claude-<namespace>-<4 hex>`; with a title that slugs to nothing (`"!!!"`) the `<harness>-…` form; a second session titled alike gets `fix-the-login-bug-<4 hex>`; an explicit `alias` another holds is `NameTaken`; the same alias by the same `member_id` is fine.
  - `test_a_re_register_keeps_key_and_name_and_mints_a_token`: same `member_id`, no alias: same `member_key`, same name, a new token, the old token `MemberForbidden`. An explicit new `alias` renames, and `find(ns, old)` is `None` while `find(ns, new)` is the member.
  - `test_a_configured_agents_name_is_taken` (enabled `assistant` and disabled `reviewer` in `default`): join and register of `default/assistant` and `default/reviewer` are `NameTaken`; `ops/assistant` is fine.
  - `test_heartbeat_updates_title_and_status_and_revives`: title and status change; after the presence lapses (`ttl 1`), a heartbeat makes `online` again; on a member whose record expired it is `MemberNotFound`.
  - `test_heartbeat_with_the_wrong_or_no_token_is_forbidden`: `None`, `""`, another member's token.
  - `test_binding`: a joined member's heartbeat with `member_id="claude:s1"` sets it and `key_of_member_id("claude:s1")` is its key; a second joined member binding the same id raises `NameTaken` (the id claim is held); a different id on the first replaces the first and frees `claude:s1`; a self-registered member's heartbeat with a `member_id` other than its own is `InvalidRequest`; the same one is fine.
  - `test_leave`: presence gone, `online False`, record kept, `left True`; a second `leave` with the token is a no-op; `heartbeat` after `leave` is `MemberForbidden`; a join of the same name clears `left`.
  - `test_roster_is_newest_first_and_skips_expired_records`.
  - `test_find_is_none_for_an_unknown_name`.
- [ ] **Step 2: Run** `pytest tests/test_members.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement the two request models** in `domain/members.py` (a helper `slug_of(text: str) -> str` there too: lowercase, runs of non-`[a-z0-9]` to `-`, trimmed of `-`, cut to 64 and trimmed again; it is the one slugger, and Task 7's `workspace_namespace` uses it).
- [ ] **Step 4: Implement `Members`.** `register` order, so a crash between steps leaves nothing a retry can't repair: (1) check the configured-name clash; (2) resolve the key (`member_id` claim for a registering session, the name claim for a join); (3) resolve and claim the name, releasing the old one on a rename; (4) write the record with `token_hash` of the new token; (5) set the presence; (6) add to the index. **Presence is set last-but-one and the record before it, so a visible presence always has a record.** `heartbeat` and `leave` read the record, check `token_matches` and `left`, then `update`. `leave` deletes the presence and sets `left`. Comment the two places a presence starts and ends (`register`, `leave`) with "#16's wake and `lapse:` timer hang here (MAIL-7, MAIL-16)".
- [ ] **Step 5: Register** `Members` and `MemberRecords` in `MembersComponent.register`; export `Members` and `Member` from `hub/__init__.py`.
- [ ] **Step 6: Run** the tests, then the full checks. Expected: PASS.
- [ ] **Step 7: Commit.**

```bash
git add kubed/hotline/domain kubed/hotline/hub kubed/hotline/components.py tests/test_members.py
git commit -m "feat(members): register, join, heartbeat and leave under one name per namespace (MBR-15 to MBR-22)"
```

### Task 4: Members in the directory, `list_agents` and `GET /agents` (MBR-1, MBR-18, HTTP-2)

**Files:**
- Modify: `kubed/hotline/domain/cards.py`, `kubed/hotline/views.py`, `kubed/hotline/hub/directory.py`, `kubed/hotline/hub/hub.py`, `kubed/hotline/a2a/service.py` (`default_agent`), `kubed/hotline/http/routes.py`, `tests/test_directory.py` (the one direct `Directory(registry)` call)
- Test: `tests/test_members_directory.py`

**Interfaces:**
- Consumes: `Members.find`, `Members.roster`, `Member` (Task 3).
- Produces:
  - `AgentCard.labels: dict[str, str]` (domain) and `AgentView.labels: dict[str, str]`;
  - `Directory(backends: BackendRegistry, members: Members)`, and
    - `cards(self, *, status="online", kind=None, scope=EVERY, namespace=None, labels: Mapping[str, str] | None = None, members: bool = True) -> list[AgentCard]`;
    - `card` and `require` unchanged in signature and raises, but a configured agent is looked up in memory first and a member by `Members.find` second; a `scope` with items sees configured agents only;
    - `member_card(member: Member) -> AgentCard`, as in Design's "The card";
  - `Hub._refuse_member(card: AgentCard) -> None`, called in `accept` right after `require`, raising `InvalidRequest` for `card.kind == "member"`;
  - `GET /agents` accepts `label` (repeatable) and returns members with `kind: "member"` and `labels`.

- [ ] **Step 1: Write the failing tests** in `tests/test_members_directory.py` (the `members` fixture and `Directory` from the app):
  - `test_a_member_is_listed_with_its_labels_and_status`: after a join, `cards(status="all")` has the two configured agents then the member: `kind == "member"`, `status == "online"`, `labels` as joined, `title` the name, `skills` one `mail` skill, `capabilities.streaming is False`; after `leave`, `status == "offline"`; `cards()` (default `online`) then omits it.
  - `test_a_busy_member_is_busy`: heartbeat `status="busy"` shows `busy` and passes the `status="busy"` filter.
  - `test_namespace_and_kind_filters`.
  - `test_label_filter_pairs` over `GET /agents` with the `http` client and a joined member `ops/x` labelled `{"role": "code", "a": "b=c"}`: `?label=role=code` finds it; `?label=role=code&label=a=b=c` finds it (value `b=c`); `?label=role=review` is empty; `?label=x`, `?label==v` and `?label=` are `400` with `{"error": "invalid_request", "detail": …}`; a configured agent never matches any label filter.
  - `test_get_agents_shows_labels_and_kind`: the body's member entry has `labels` and the configured ones `labels == {}`.
  - `test_card_and_require_find_a_member_without_listing`: with the `asked` spy, `require("assistant")` makes no store call; `require("ops/x")` makes only the `name:` read, the record read and the presence read, and never the index (`idx:members`).
  - `test_require_an_offline_member_is_agent_offline_and_an_unknown_one_unknown`.
  - `test_a_scope_with_items_reaches_configured_agents_only`: `Selection.parse("ops/*")` yields no member.
  - `test_the_default_agent_still_counts_configured_agents_only`: one configured agent and two members: `A2A.default_agent()` is still that agent.
  - `test_a_send_to_a_member_is_refused`: `hub.accept("alice", SendRequest(to="ops/x", message="hi"))` raises `InvalidRequest` whose text is `'ops/x' is a member, and mail to members isn't served yet.`; no task is created (`records.list` is empty).
  - `test_list_agents_over_mcp_shows_a_member`: an MCP `list_agents` call (the `Client` pattern of `test_tools.py`) returns the member with its `labels`.
- [ ] **Step 2: Run** `pytest tests/test_members_directory.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `AgentCard.labels`, `AgentView.labels` (set in `AgentView.of`; the card's `metadata` still never leaves), `Directory`'s constructor and methods, and `Hub._refuse_member`. `member_card` builds from a `Member`; `cards` appends `member_card`s after the configured ones, filtering `status`, `kind`, `namespace` and every pair of `labels`. `A2A.default_agent` passes `members=False`. Update `tests/test_directory.py`'s one `Directory(registry)` to resolve `Directory` from an app instead, or pass `await create_app({}).resolve(Members)`.
- [ ] **Step 4: Implement the route's filter** in `http/routes.py`: a `LABEL = Param("label", in_="query", description="KEY=VALUE, repeatable; every pair must match.")`, parsed with `request.query_params.getlist("label")`, split on the first `=`; a bad pair is the `400` with `"label must be KEY=VALUE."`. Add the 400 to `errors=` text ("A filter's value isn't one this route takes." already covers it).
- [ ] **Step 5: Regenerate** `generated/` and the wiki's generated pages. Run the tests and the full checks. Expected: PASS.
- [ ] **Step 6: Commit.**

```bash
git add kubed/hotline tests/test_members_directory.py tests/test_directory.py generated
git commit -m "feat(members): members in the directory, with labels and the label filter"
```

### Task 5: A member's Agent Card carries labels and presence (A2A-19)

**Files:**
- Modify: `kubed/hotline/a2a/wire.py`, `kubed/hotline/a2a/mapping.py`
- Test: `tests/test_members_card.py`

**Interfaces:**
- Consumes: `AgentCard.labels`, `AgentCard.kind`, `AgentCard.status` (Task 4).
- Produces:
  - `wire.AgentExtension(Wire)`: `uri: str`, `required: bool = False`, `params: dict[str, Any] | None = None`, with `description: str | None = None`;
  - `wire.AgentCapabilities.extensions: list[AgentExtension] | None = None`;
  - `MAIL_EXTENSION = "https://github.com/kubed-io/hotline/wiki/Mail"` in `a2a/mapping.py`; `card_of` adds the extension for `card.kind == "member"` only, and takes `streaming` and `push_notifications` from the domain card's capabilities.

- [ ] **Step 1: Write the failing tests** in `tests/test_members_card.py` (an app with a joined member `ops/x`, labels `{"role": "code"}`, served over `httpx2.ASGITransport`, as `test_a2a_cards.py` does):
  - `test_a_member_card_declares_the_mail_extension`: `GET /agents/ops/x/.well-known/agent-card.json` is `200`, and `capabilities.extensions == [{"uri": MAIL_EXTENSION, "required": False, "params": {"labels": {"role": "code"}, "presence": "online"}}]`; `capabilities.streaming is False`; `supportedInterfaces[0].url` ends `/agents/ops/x/a2a`.
  - `test_presence_is_offline_after_leave`: the card is still served for an offline member? **It is a `404`** (A2A-5: a disabled agent's card is a 404, and `require` raises `AgentOffline` for offline); assert that, so #21 revisits it knowingly.
  - `test_a_configured_agents_card_has_no_extension`: `capabilities` has no `extensions` key (the route dumps `exclude_none`), and its `streaming` is still `true`.
  - `test_waiting_and_wake_are_absent`: `params` has exactly `labels` and `presence`.
  - `test_the_a2a_sdk_parses_a_member_card`: parse the card JSON with the SDK's card model as `tests/test_a2a_conformance.py` does for a configured agent (read that file for the call shape), with `pytest.importorskip("a2a")`.
  - `test_card_uri_resource_serves_the_same`: `card://ops/x` over MCP returns the same JSON.
- [ ] **Step 2: Run** `pytest tests/test_members_card.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the wire models and `card_of`'s change. `Wire` already camel-cases and the route dumps `by_alias=True, exclude_none=True`, so `params` and `extensions` need no extra handling.
- [ ] **Step 4: Regenerate** `generated/` (the card's schema gains the extension) and the wiki pages. Run the tests and the full checks. Expected: PASS.
- [ ] **Step 5: Commit.**

```bash
git add kubed/hotline/a2a tests/test_members_card.py generated
git commit -m "feat(members): a member's card declares the Mail extension with labels and presence"
```

### Task 6: The HTTP control plane (MBR-3: register, heartbeat, DELETE; MBR-20, MBR-22)

**Files:**
- Create: `kubed/hotline/http/members.py`
- Modify: `kubed/hotline/components.py` (`MembersComponent.register` calls `members.register(mcp)`), `generated/openapi.yaml`
- Test: `tests/test_members_routes.py`

**Interfaces:**
- Consumes: `Members`, `Registration`, `Heartbeat`, `Joined`, the three errors (Tasks 2 and 3).
- Produces, in `kubed.hotline.http.members`, `register(mcp: QuickMCP) -> None` declaring, each with `mcp.route`, a `response=`/`responses=` and `errors=` with a 4xx (the route test requires one):
  - `POST /members/register`, `body=Registration`, `response=Joined`, errors 400 and 409; **not `public`** (gateway auth applies, MBR-22);
  - `POST /members/{member_key}/heartbeat`, `body=Heartbeat`, `204`, errors 400, 403, 404; parameter `Hotline-Member-Token` (header);
  - `DELETE /members/{member_key}`, `204`, errors 403, 404; the same header.
  - `MEMBER_TOKEN = Param("Hotline-Member-Token", in_="header", description="The member's current token (MBR-22).")`.
- The error mapping is one table in the module: `MemberNotFound` to 404 `not_found`, `MemberForbidden` to 403 `forbidden`, `NameTaken` to 409 `conflict`, `InvalidRequest` and a pydantic `ValidationError` to 400 `invalid_request`, `StoreConflict` and `StoreUnavailable` to 503 `unavailable` with the fixed detail `Hotline's store is busy; try again.`, every body `{"error", "detail"}`. A `ValidationError`'s detail is each error's location and message joined, never its input.

- [ ] **Step 1: Write the failing tests** in `tests/test_members_routes.py` over the `http` client and the `engine`-backed app:
  - `test_register_is_a_join_without_member_id`: `POST /members/register {"namespace": "selenium-flow", "name": "code-245", "labels": {"role": "code"}}` is `200` with `{member_key, member_token, address: "selenium-flow/code-245"}`, and `GET /agents?namespace=selenium-flow` lists it online.
  - `test_register_with_member_id_derives_a_name`: `{"member_id": "claude:s1", "harness": "claude", "namespace": "ops", "title": "Fix it"}` returns `ops/fix-it`; again with the same `member_id` returns the same key and a new token.
  - `test_a_bad_registration_is_a_400_that_quotes_nothing`: the cases of Task 3's list over HTTP, plus a body that isn't JSON and a JSON array; each is `400` and the response text holds none of the bad values.
  - `test_a_taken_name_is_a_409`: a configured agent's name; an alias another member holds.
  - `test_heartbeat_needs_the_current_token`: no header, a wrong one: `403`; the right one `204`; an unknown key `404`; the old token after a takeover `403` (the hook reads this as "your name was taken over").
  - `test_heartbeat_updates_title_status_and_binds`: body `{"title": "T", "status": "busy"}` shows in `/agents`; body `{"member_id": "claude:s9"}` binds a joined member.
  - `test_leave` and `test_a_second_leave_is_a_204`: `DELETE` is `204`, the member is `offline` in `/agents?status=all`, a heartbeat after is `403`, a second `DELETE` is `204`; without a token `403`.
  - `test_a_store_failure_is_a_503_with_a_fixed_text`: monkeypatch `Store.update` to raise `StoreConflict("key hotline:secret")` and `StoreUnavailable("redis at 10.0.0.1 down")`; the body is exactly the fixed text and the response holds neither `secret` nor `10.0.0.1`.
  - `test_every_members_route_is_in_the_document_with_a_4xx`: `/members/register`, `/members/{member_key}/heartbeat`, `/members/{member_key}` are in `/openapi.json`, and `Hotline-Member-Token` is a header parameter of the last two; `tests/test_routes.py`'s own 4xx test still passes.
  - `test_the_token_is_never_logged`: with `caplog` at DEBUG over a join, a heartbeat and a refused heartbeat, no record's text holds the returned token.
- [ ] **Step 2: Run** `pytest tests/test_members_routes.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `http/members.py`: each handler reads its body (`await request.json()` in a `try`, then `Model.model_validate`), the token from the header (`None` when blank), resolves `Members` with `await mcp.resolve(Members)`, calls it, and maps the answer. Wrap each call in one helper `refusals()` (a context manager returning the mapped `JSONResponse`) so no handler has its own try ladder. Log a refusal at INFO by type only.
- [ ] **Step 4: Register** the routes from `MembersComponent.register`. Regenerate `generated/` and the wiki pages. Run the tests, the full checks, and the Redocly lint. Expected: PASS.
- [ ] **Step 5: Commit.**

```bash
git add kubed/hotline/http/members.py kubed/hotline/components.py tests/test_members_routes.py generated
git commit -m "feat(members): /members/register, heartbeat and DELETE, with the member token"
```

### Task 7: `hotline member` and direct-store mode (MBR-15, MBR-17, MBR-19, MBR-21, MAIL-1)

**Files:**
- Create: `kubed/hotline/workspace.py`, `kubed/hotline/member_cli.py`
- Modify: `kubed/hotline/main.py`, `tests/test_main.py`, `pyproject.toml` (comment on `[project.scripts]` only)
- Test: `tests/test_workspace.py`, `tests/test_member_cli.py`

**Interfaces:**
- Consumes: `Registration`, `Heartbeat`, `Joined`, `slug_of` (Task 3), `Members` (direct mode), the routes (HTTP mode), `build`, `components` and `load_config` for direct mode.
- Produces:
  - `workspace.workspace_namespace(cwd: Path, environ: Mapping[str, str]) -> str`, as Design says;
  - `member_cli.run(argv: Sequence[str], environ: Mapping[str, str], cwd: Path | None = None) -> int`: the `member` subcommands `join`, `heartbeat`, `leave`;
  - `main.cli(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> int`: sends `member …` to `member_cli.run`, anything else to the `Cli`, now named `server` in `main.py`; `__main__.py` and the console script are unchanged. The `Cli` is given `commands={"member": Command(fn, "compose", "join, heartbeat and leave as a member")}` for the help alone.
  - `join` flags: `--namespace`, `--name` (required), `--label KEY=VALUE` (repeatable), `--harness`, `--env-file`.
  - `heartbeat` flags: `--title`, `--status {online,busy}`.
  - Transport is chosen by `HOTLINE_URL`, as Design says; the HTTP client is `httpx2.Client` with a timeout of 10 seconds, redirects off.

- [ ] **Step 1: Write the failing tests.**
  - `tests/test_workspace.py`: `test_the_environment_wins` (`HOTLINE_NAMESPACE=Ops_Team` gives `ops-team`); `test_a_git_remote_names_the_repository` in a `tmp_path` with `git init` and `git remote add origin https://github.com/kubed-io/selenium-flow.git` gives `selenium-flow` (also an `git@github.com:kubed-io/Selenium_Flow.git` form gives `selenium-flow`); `test_no_remote_uses_the_directory`; `test_a_first_remote_other_than_origin_is_used`; `test_nothing_sluggable_is_default` (a directory named `___`); `test_git_missing_falls_back` (`PATH` emptied via `monkeypatch`); a name over 64 characters is cut to a valid slug.
  - `tests/test_member_cli.py`, run both modes through one parametrised fixture. **HTTP mode** serves the app with `tests/served.py`'s `serving` (read it for the call shape; an end-to-end test fakes nothing inside Hotline) and sets `HOTLINE_URL`; **direct mode** uses a Redis `engine` and `{"STORE_ENGINE": "redis", "REDIS_HOST": …, "STORE_PREFIX": …}` as `environ`, so it is skipped with no `HOTLINE_TEST_REDIS_HOST`. A direct-mode test then asks the app built over the same Redis (the `engine` fixture's prefix) for the member.
    - `test_join_prints_the_member_and_the_credentials`: `cli(["member", "join", "--namespace", "selenium-flow", "--name", "code-245", "--label", "role=code", "--label", "number=245"], env)` returns 0 and prints three lines, `HOTLINE_MEMBER=selenium-flow/code-245`, `HOTLINE_MEMBER_KEY=mbr_…`, `HOTLINE_MEMBER_TOKEN=mtk_…`; the member is online in `/agents` with both labels.
    - `test_join_with_an_env_file_prints_only_the_member`: stdout is exactly `HOTLINE_MEMBER=selenium-flow/code-245\n`; the file holds all three lines, appended after existing content (a pre-written `A=1` line survives); a new file is `0600`; the token is in no output (`capsys`).
    - `test_a_re_join_takes_over_the_name`: the second join's token works, the first's heartbeat exits 1 with the text "the member's token is not current: its name may have been taken over".
    - `test_heartbeat_and_leave_read_the_environment`: with `HOTLINE_MEMBER_KEY` and `HOTLINE_MEMBER_TOKEN` set, `member heartbeat --title T --status busy` returns 0 and the card shows it; `member leave` returns 0, the member is offline, and a second `leave` returns 0. Without the variables: exit 2 naming them (not their values).
    - `test_the_namespace_defaults_to_the_workspace`: no `--namespace`, `HOTLINE_NAMESPACE=ops` gives `ops/…`; with it unset and `cwd=tmp_path/"My Repo"` gives `my-repo`.
    - `test_usage_errors_exit_2`: no subcommand, a missing `--name`, `--label novalue`, an unknown flag, `--status offline`. Stderr names the problem, never a token.
    - `test_no_transport_exits_1_naming_both_settings`: neither `HOTLINE_URL` nor `STORE_ENGINE=redis`; `STORE_ENGINE=memory` too. The message names `HOTLINE_URL` and `STORE_ENGINE`.
    - `test_an_unreachable_server_exits_1_without_the_url`: `HOTLINE_URL=http://user:pw@127.0.0.1:1/` exits 1 and the output holds neither `user` nor `pw`.
    - `test_hotline_token_is_sent_as_a_bearer`: a tiny recording ASGI app stands in for the server and sees `Authorization: Bearer <value>`.
  - In `tests/test_main.py`: `test_help_lists_the_member_command` (`cli(["--help"], {})` prints a line starting `member`), and the existing schema, version, config-error and `serve` tests pass unchanged.
- [ ] **Step 2: Run** `pytest tests/test_workspace.py tests/test_member_cli.py tests/test_main.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `workspace_namespace`** with `subprocess.run(["git", "-C", str(cwd), "remote", ...], capture_output=True, text=True, timeout=5, check=False)`, catching `OSError` and `subprocess.TimeoutExpired`; the last segment of the remote's path after splitting on `/` and `:`, minus `.git`; then `slug_of`.
- [ ] **Step 4: Implement `member_cli.run`.** One `argparse.ArgumentParser(prog="hotline member")` with subparsers, `exit_on_error=False`, so every usage error is code 2 with its text on stderr (override `error` to raise a private exception the runner catches). Build `Registration`/`Heartbeat` and let a `ValidationError` become exit 2 with each error's location and message (never its input). Two small transport classes with one interface, `register(reg) -> Joined`, `heartbeat(key, token, change) -> None`, `leave(key, token) -> None`: `HttpTransport` (maps `400`, `403`, `404`, `409`, `503` to the same refusal texts and exit 1) and `DirectTransport` (loads the config with `load_config(components=components(), argv=[], environ=environ)`, builds `build(loaded)`, runs `Members` inside `asyncio.run`, and maps the same `HotlineError`s). The direct transport's `run` closes nothing it cannot close publicly; the process exits right after.
- [ ] **Step 5: The dispatcher** in `main.py`, and the `Command` for help. Comment on `[project.scripts]` that `hotline member` is dispatched in `main.cli` because a kubed-mcp command cannot take its own arguments (0.10.2).
- [ ] **Step 6: Run** the tests and the full checks (the CLI's help is in the generated wiki's notes only if `Configuration.md` lists commands; run `generate_wiki.py` and keep what it writes). Expected: PASS.
- [ ] **Step 7: Commit.**

```bash
git add kubed/hotline/workspace.py kubed/hotline/member_cli.py kubed/hotline/main.py pyproject.toml tests/test_workspace.py tests/test_member_cli.py tests/test_main.py
git commit -m "feat(members): hotline member join, heartbeat and leave, over HTTP or the store"
```

### Task 8: Changelog, AGENTS.md and the wiki

**Files:**
- Modify: `CHANGELOG.md` (`[Unreleased]` only), `AGENTS.md`; on the wiki: `wiki/superpowers/specs/members.md`, `config.md`, `mail.md`, `a2a.md`, `http.md`, and the generated pages
- Test: none of its own; the full checks stand for this task

**Interfaces:**
- Consumes: everything above. Produces: the documents, nothing else.

- [ ] **Step 1: CHANGELOG `[Unreleased]`, under Added** (one short line each):
  - "`hotline member join`, `heartbeat` and `leave` put a session or a runner turn in Hotline's pool under `<namespace>/<name>`, over HTTP or straight to a Redis store."
  - "`POST /members/register`, `POST /members/{member_key}/heartbeat` and `DELETE /members/{member_key}`, guarded by a per-member token."
  - "Members appear in `list_agents`, `GET /agents` and as Agent Cards, with labels and presence; `GET /agents` filters by `label=KEY=VALUE`."
  - "The `members` config section: `ttl`, `join_ttl`, `undelivered_ttl`, `bus_ingress` and per-namespace settings."
- [ ] **Step 2: AGENTS.md.**
  - Layout rows for `member_cli.py`, `workspace.py`, `hub/members.py`, `hub/member_records.py` and `http/members.py`; the `main.py` row says `cli` dispatches `member`.
  - Invariants, new bullets:
    - "**Member records live in `hub/member_records.py`.** Only it, and `hub/records.py`, builds a key or reads a TTL. A member is keyed by `member_key`, never by its address."
    - "**A member's token is stored only as its SHA-256** and travels in `Hotline-Member-Token`, never `Authorization`. No text, log or refusal holds it."
    - "**`main.cli` is a dispatcher:** `hotline member …` goes to `member_cli.run`, because a kubed-mcp `Command` cannot take its own arguments (0.10.2). Everything else is the `Cli`."
    - "**`A2A.default_agent` counts configured agents only:** `Directory.cards(members=False)`."
    - "**A send to a member is refused in `Hub._refuse_member`** until #15 serves mail."
    - "**Direct-store mode refuses a memory store:** its members would die with the process."
  - Rule 4's wiki list is unchanged.
- [ ] **Step 3: Wiki, on the wiki's `issue-14` branch, committed by the job, with the submodule pointer moved.** Drop *(proposed)* from each row this PR fully builds, and write what the plan decided:
  - **MBR-1:** the derivation of an alias (given, else the current, else the title's slug, else `<harness>-<namespace>-<4 hex>`; a taken derived name gets key hex appended; an explicit alias that is held is `409`).
  - **MBR-2:** two values, presence and record; the record outlives presence by `undelivered_ttl`; a heartbeat on a lapsed presence revives it.
  - **MBR-3:** stays *(proposed)* (the `inbox/*`, `reply` and `/hooks/claude` rows are #15 and #18). Its register row says a join is without `member_id` (`name` required) and a registering session with (`alias` optional); heartbeat takes `title`, `status` and an optional `member_id`, which binds a joined member (MBR-16); register answers `200`, heartbeat and `DELETE` `204`; the token is the `Hotline-Member-Token` header; `DELETE` is idempotent.
  - **MBR-15 to MBR-17, MBR-20, MBR-21:** drop *(proposed)*; MBR-21's CLI output rule (`--env-file` keeps the key and token off stdout); MBR-16 says binding is the heartbeat's `member_id` and that the hook that sends it is #18.
  - **MBR-18:** the label limits.
  - **MBR-19:** `HOTLINE_URL`, `HOTLINE_TOKEN` (a bearer for the gateway), `STORE_ENGINE=redis`; a memory store is refused.
  - **MBR-22:** the header, `403` versus `404`, `left`, and that a configured agent's name is `409` (MAIL-15's join half).
  - **CFG-13:** drop *(proposed)*; `webhook.timeout` default `10` seconds; the `undelivered_ttl` check is on the root.
  - **MAIL-1:** the member half is built: an empty slug is `default`; the workspace is the `origin` remote, else the first.
  - **MAIL-15:** the join half is built; the rest stays *(proposed)*.
  - **A2A-19:** `params` carries `labels` and `presence` until #15 and #16 add `waiting` and `wake`; an offline member's card is a `404` (A2A-5).
  - **HTTP-2:** `label` is built; `wake` stays *(proposed)* for #16.
- [ ] **Step 4: Run** `python scripts/generate_wiki.py`, then the full checks and the Redocly lint. `grep -rn NotImplementedError kubed/` prints what it printed before this PR (nothing this plan adds).
- [ ] **Step 5: Commit** the repo files, then the wiki branch.

```bash
git add CHANGELOG.md AGENTS.md wiki
git commit -m "docs: changelog, invariants and spec rows for members' directory and identity"
```

---

## Self-review

- **Spec coverage.** MBR-1, MBR-2: Tasks 2, 3. MBR-3's register, heartbeat and `DELETE`: Task 6; MBR-15, MBR-17: Task 7 over Task 3; MBR-16: Task 3's bind, with its caller left to #18; MBR-18: Tasks 3 and 4; MBR-19: Task 7; MBR-20: Tasks 3 and 6; MBR-21: Tasks 2, 6, 7; MBR-22: Tasks 2, 3, 6. CFG-13: Task 1. MAIL-1's member half: Tasks 3 and 7. A2A-19 (labels and presence): Task 5. HTTP-2's `label`: Task 4. MAIL-15's join half: Task 3. No row of #14 is without a task; the rest of MBR-3, MBR-4 to MBR-14, and MAIL-3 to MAIL-19 are named as later with a seam.
- **Step scan.** Each step names the files, the signature and the assertions; none says "handle edge cases".
- **Type consistency.** `Registration`, `Heartbeat`, `Joined`, `MemberRecord`, `Member`, `MemberRecords`, `Members`, `member_card`, `_refuse_member`, `slug_of` and `workspace_namespace` carry one spelling through Tasks 2 to 7. `Members.register` is the one entry for a join and a registration (Task 3), which Tasks 6 and 7 call.
- **Review Focus.** Each of the five has a named test in its owning task.
- **Proportion.** About the spec's three area rows times a few; code blocks are signatures only.

## Questions for Dr K

- **How does `hotline member` authenticate to the gateway?** MBR-22 says "gateway auth is enough", and says nothing of how the CLI presents it. This plan adds `HOTLINE_TOKEN`, sent as `Authorization: Bearer …` when set. If the runner's gateway credential is something else (a header name, mTLS), say so and Task 7 changes one function.
