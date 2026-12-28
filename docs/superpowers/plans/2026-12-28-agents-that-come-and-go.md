# Agents that come and go: Implementation Plan (#189)

> **History.** Planned on 2026-12-28 on the branch `issue-189`, against `issue-169`, from #189's
> body and the spec Dr K approved on the issue. #189 is wave 2 of epic #169, and builds decisions 5
> to 7 of the epic's plan (`2026-12-27-agents-on-other-servers.md`): the place a catalog's agents
> live, with no catalog code and no config. #159 fills it.
>
> The epic's agent answered the one question (`departed-agent-text`): an open task of a live agent
> that left fails with a new fixed text, `the agent is no longer listed`, on the `KeyError` path
> that exists, and a configured agent keeps `AGENT_GONE`. It confirmed these calls of mine:
> - no bus topic of Hotline's own: `Store.update(..., notify=True)` publishes `changed:<key>`;
> - `BackendRegistry.replace_live` keeps the registry the one synchronous lookup, fed by a loader,
>   `LiveAgents`;
> - `Directory.cards(..., live=...)`, with `A2A.catalog` and `A2A.default_agent` passing `False`;
> - notifier globs pass over a claimed namespace, `/health` stays configured-only, and the A2A
>   door serves a live agent's card and JSON-RPC.
>
> Checked against the code, two names change from the approved spec:
> - The record's builder is `records.live_agents_key(source)`, since `records.live_key` already
>   builds MAIL-30's liveness key.
> - `BackendRegistry.is_live` is not built: a live agent is exactly one in a claimed namespace, so
>   `claimed` answers every question it would.
>
> Writing the rows settled three details the approved spec left open:
> - A write of the set already stored writes and publishes nothing, so an unchanged catalog read
>   wakes no replica.
> - A skill's description is cut to 1000, as an agent's is.
> - A load that fails as the server starts leaves that set empty, and the server serves all the
>   same. An unreachable Redis still fails the boot (STA-15).
>
> The epic's agent answered a second question (`live-tools-unselected`): with no
> `Hotline-Agents`, the `agents` mode lists no live agent's tool, while the index, `GET /agents`
> and a send to its address still reach it, since one source may add 500 tools. It asked for a
> test that a `*/*` selection does list them, so the filter is the selection's and not a ban.
>
> The spec rows are this plan's. STA-20 (`state.md`) and BCK-39 (`backends.md`) are new, BCK-36
> is amended, and MAIL-42 (`mail.md`) is written whole with its inbox half. Where another row
> counts configured agents only, a clause marked *(proposed)* says what a live agent does: TNT-4,
> MCP-7, MCP-23, A2A-6, HTTP-1, DOM-1's `name` and `status`, MAIL-34, MAIL-41, BCK-27, BCK-33 and BCK-34.
> The spec carries no history: this plan holds the order and the decisions.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** a live set of agents per source, kept in the store and held in every replica's memory,
that the registry, the directory and the turn path reach beside the configured agents.

**Architecture:** pure models in `backends/live.py`. One record per source, written and read by
`LiveRecords` in `hub/records.py`. The registry keeps each set resolved in memory, so every lookup
stays synchronous. A loader, `LiveAgents` in `hub/live.py`, started by `HubComponent`, moves the
store's sets into the registry before serving, on each `changed:` message and every 30 s. The
claimed namespaces are fixed when the server starts, so the inbox checks read them synchronously.

**Tech Stack:** Python 3.11+, pydantic, kubed-mcp's `Store`, `Bus` and container, pytest. No new
dependency.

**Spec:** the wiki's `superpowers/specs/state.md` (STA-1's key, STA-20), `backends.md` (BCK-27,
BCK-33, BCK-34, BCK-36, BCK-39) and `mail.md` (MAIL-34, MAIL-41, MAIL-42), with one clause each in
`tenants.md` (TNT-4), `mcp-surface.md` (MCP-7, MCP-23), `a2a.md` (A2A-6), `http.md` (HTTP-1) and
`domain.md` (DOM-1).

---

## Design

### Decided

1. **The models are in `kubed/hotline/backends/live.py`**, pure, importing nothing of `hub/`.
   - `LiveSource`: a frozen dataclass with `name: str` (a slug), `namespace: str` (a slug),
     `tenants: tuple[str, ...] | None` (slugs, never empty) and `origins: tuple[Origin, ...]`. It
     raises `ValueError` in `__post_init__` for a bad slug, an empty `tenants` or the namespace
     `default`.
   - `LiveSources`: a frozen dataclass, `sources: tuple[LiveSource, ...] = ()`, iterable, with
     `namespaces -> frozenset[str]` and `named(name) -> LiveSource` (`KeyError`). Its
     `__post_init__` refuses two sources with one name or one namespace (`ValueError`, naming the
     name or the namespace).
   - `LiveAgent`: a frozen pydantic model with `name` (`SLUG`), `title: str | None`, `description:
     str = ""`, `skills: tuple[AgentSkill, ...] = ()`, `backend` (`SLUG`) and `params: dict[str,
     str]` (strict `str` values, keys `PARAM_KEY`). A `mode="before"` validator applies BCK-39's
     cuts. It removes each character of Unicode category `Cc`, except that `\t`, `\n` and `\r`
     each become one space. Then it cuts to the lengths in BCK-39: `TITLE_MAX = 200` (a title, a
     skill's `id` and `name`, a tag), `DESCRIPTION_MAX = 1000` (a description, a skill's too),
     `SKILLS_MAX = 20` and `TAGS_MAX = 20`. A title left empty is
     `None`. A bad name, backend or params key is refused: those are #159's to make slugs.
   - `entry_of(source: LiveSource, agent: LiveAgent) -> AgentEntry`: the agent as an
     `AgentEntry`, with the source's namespace and tenants, `enabled`, no `accepts`, and `params`
     as plain `str`.
2. **The record** is `l:<source>:agents`, built only by `records.live_agents_key(source)`, which
   refuses a source that is not a slug. `records.live_agents_topic(source)` returns
   `f"changed:{live_agents_key(source)}"`, as `changed_topic` does for a task: it names
   kubed-mcp's own `changed:` topic of the key, and Hotline publishes nothing on it itself. `LIVE_MAX = 500`
   sits in `records.py`. `LiveRecords(store: Store)`, registered by `HubComponent`, has:
   - `replace(source: str, agents: Sequence[LiveAgent]) -> bool` writes
     `{"entries": [a.model_dump(mode="json") ...]}` with `Store.update(..., create=True,
     notify=True)`, no `ttl`. Its mutator returns `Store.KEEP` when the stored entries are equal,
     and the method returns whether it wrote. Over `LIVE_MAX`, or a name twice, it raises
     `ValueError` before the store is asked.
   - `read(source: str) -> tuple[LiveAgent, ...]`: `()` for no record. A value that doesn't
     validate raises `ValidationError` for the loader to log.
3. **The registry keeps the live layer** (`backends/registry.py`):
   - `BackendRegistry.__init__` gains `sources: LiveSources = LiveSources()` last. It raises
     `ValueError` when a source claims a namespace a configured agent is in.
   - `_agents` stays the configured agents' dict, since `tests/test_jobs.py` deletes from it.
     `_live: dict[str, dict[tuple[str, str], tuple[AgentEntry, BackendConfig]]]` holds the sets
     by source, and `_given: dict[str, tuple[LiveAgent, ...]]` holds the last set handed in.
   - `replace_live(source: str, agents: Sequence[LiveAgent]) -> None` returns at once when
     `agents` equals `_given[source]`. Otherwise it resolves each agent through `entry_of` and
     `resolve(..., origins=source.origins)`, and leaves out one whose backends entry is unknown
     or whose `resolve` raises `ValueError`. Each one left out is one WARNING naming the source
     and the agent, never `resolve`'s text. It then swaps the source's dict whole. An undeclared
     source is a `KeyError`.
   - `kind`, `is_resolved`, `resolved` and `line` look in `_agents`, then in the live dicts.
     `agents_in(tenant)` gives the configured agents in config order, then each source's in
     source order and set order. `agents` and `addresses` stay configured-only.
   - `claimed -> frozenset[str]` is `sources.namespaces`. `has_no_inbox(address: str) -> bool`
     is true for a configured agent's address or one in a claimed namespace. It takes a plain
     canonical `<namespace>/<name>`.
4. **BCK-36's origins** ride a new resolve-only field on `BackendConfig`: `origins:
   SkipJsonSchema[tuple[Origin, ...] | None] = None`, which joins `title`, `namespace` and
   `backend` in `_agents_fields_only_by_resolving`. `resolve(...)` gains `origins: tuple[Origin,
   ...] | None = None` and puts it in the validated data. `Origin` is imported from
   `backends/outbound.py`, which imports nothing of Hotline.
5. **The wiring** (`components.py`):
   - `BackendsComponent.register` adds `mcp.singleton(LiveSources, lambda: LiveSources())`.
   - The registry's factory becomes `async`. It resolves `LiveSources` from the container and
     still shares the one holder with `start`, which awaits it.
   - `NotifierRegistry`'s factory becomes `async` too, and passes
     `claimed=(await mcp.resolve(LiveSources)).namespaces`.
   - A test sets the sources with `app.override(LiveSources, LiveSources((...)))` before anything
     resolves the registry.
6. **The loader** is `LiveAgents` in `kubed/hotline/hub/live.py`. It takes `records:
   LiveRecords`, `bus: Bus`, `backends: BackendRegistry` and `sources: LiveSources`, and holds
   `LIVE_RELOAD = 30`.
   - `load(source: str) -> None` reads the record and hands it to `replace_live`. A failure is
     one WARNING naming the source and the exception's type, and the set in memory stays.
   - `start()` loads every source, then starts one asyncio task. The task runs one loop per
     source in an anyio task group. Each round is `bus.wait_for(live_agents_topic(name), check,
     timeout=LIVE_RELOAD)`, whose `check` loads and returns `None`. That covers a load at each
     round's start and one on each message, with no gap between them. A round that ends in under
     a second (the bus closed or failed) sleeps out the rest of `LIVE_RELOAD`, so the loop never
     spins.
   - kubed-mcp may run `start` twice before a `stop` (`Component`'s docstring), so `LiveAgents`
     counts starts. Only the first starts the task, and the last `stop` cancels it and awaits it.
   - `HubComponent` gets `start` and `stop`, which resolve `LiveAgents` through a resolver kept
     at `register`, as `BackendsComponent` keeps its registry. It starts after the store
     built-in and after `BackendsComponent`, so the registry is built.
7. **A claimed namespace has no inbox** through one predicate. `Inboxes` (`touch`, `landed`,
   `read`, `listing`, `named`), `TaskRecords`' outcome check (`records.py:526`) and
   `Directory._reaches` each replace `backends.addresses | NO_NAMES` with `plain(a) in NO_NAMES
   or backends.has_no_inbox(plain(a))`. `NotifierRegistry(entries, build, *, claimed:
   frozenset[str] = frozenset())`: `covering` returns `[]` for a claimed namespace, so `covers`,
   `listeners`, `Directory.own` and `Notifications` all pass over it.
8. **The directory** gets `Directory.cards(..., live: bool = True)`. With `False` it drops each
   card whose namespace is in `backends.claimed`. `A2A.catalog` and `A2A.default_agent` pass
   `live=False`. `Directory.select(tenant, scope)` with no items (`scope.items is None`) drops
   them too, in its own step after `_chosen`, never inside `_chosen`, which `cards` reads too, so the `agents` mode with no `Hotline-Agents` lists no live agent's tool (MCP-23,
   the epic's answer to `live-tools-unselected`). Any item that selects a live agent, `*/*`
   included, lists its tool. `card`, `require` and the index still reach every live
   agent. Nothing else changes: `_card` already makes a resolved, enabled entry with no
   `accepts` an `online` card of its backends entry's kind.
9. **Departure** (`hub/hub.py`): `NOT_LISTED = "the agent is no longer listed"` sits beside
   `AGENT_GONE`. `Hub._gone(agent: str) -> str` returns `NOT_LISTED` when the agent's namespace
   is in `backends.claimed`, else `AGENT_GONE`.
   - The turn (`_send_and_store`) awaits `self._line(...)` in a `try` of its own. Its `KeyError`
     there becomes `TurnResult(state=FAILED, status_message=self._gone(agent))`, logged as one
     WARNING naming the task, with no traceback. A `KeyError` a backend raises still reaches the
     generic handler.
   - `check_job` and `job_lapsed` take their text from `_gone(record.agent)` in place of
     `AGENT_GONE`. The event and cancel paths keep logging only.

### Global Constraints

- Python 3.11 floor; no 3.12+ syntax. No new dependency.
- No route or config changes, so `generated/` and the generated wiki pages stay as they are, and
  both `--check`s prove it.
- No task touches `CHANGELOG.md`: a user sees nothing until #159. **Step for Dr K:** give the
  pull request the `no changelog` label before CI's `PR Tasks` runs on it.
- No task changes a file under `.github/`.
- Every key goes through a `records.py` builder. `live_agents_key` is the one key with neither
  `t:<tenant>:` nor `b:<backend>:` (STA-1).
- Each task takes off the *(proposed)* of the rows it finishes, and keeps true the `AGENTS.md`
  lines that describe what it changes.
- The checks every task passes:
  - `ruff check .`
  - `ruff format --check .`
  - `pytest` (the Redis cases need `HOTLINE_TEST_REDIS_HOST`; without it they are skipped, and CI
    runs them)
  - `python scripts/generate_wiki.py --check`
  - `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`
  - model-docs' check, `python3 <ultrapowers>/skills/model-docs/scripts/check.py
    wiki/superpowers/specs`: only the four `Specification.md` link problems the base has.

### Review Focus

1. **A `params` value that reads like a reference** (`env://HOME`) is text. It fills its
   placeholder as written and is never read (Task 3).
2. **A set whose every agent names an unknown backend** leaves the source empty, with one WARNING
   per agent when the set changes and none on an unchanged reload (Task 3).
3. **A record that fails to load as the server starts** (a value that doesn't validate, a store
   error) leaves that source empty with one WARNING, the server still serves, and a later round
   loads the set once it reads (Task 4).
4. **A bare name beside a live agent of the same name** (`default/x` configured, `cat/x` live):
   a bare `x` is still `default/x` (MAIL-2), and `cat/x` is reached only by its address (Task 6).
5. **A turn already sent when its agent leaves** runs to its end and stores its result. Only the
   next turn fails (Task 7).

---

### Task 1: The live models (BCK-39's source and agent)

**Files:**
- Create: `kubed/hotline/backends/live.py`, `tests/test_live.py`
- Modify: `AGENTS.md` (a Layout row for `backends/live.py`)

**Interfaces:**
- Produces: `LiveSource`, `LiveSources`, `LiveAgent`, `entry_of`, and the constants
  `TITLE_MAX`, `DESCRIPTION_MAX`, `SKILLS_MAX` and `TAGS_MAX` (Decided 1).

**Seams:**
- **`LiveAgent.model_validate`**: it catches a control character kept, a cut at the wrong
  length, a skill or tag past 20, and a non-slug name or a `SecretStr` param accepted.
- **`LiveSource(...)` and `LiveSources(...)`**: they catch a duplicate, `default`, or empty
  `tenants` let through.
- **`entry_of`**: it catches an entry that takes its namespace or tenants from anywhere but the
  source.

- [ ] **Step 1: Write the failing tests** in `tests/test_live.py` (`pytestmark =
  pytest.mark.unit`):
  - `test_a_strangers_text_is_stripped_and_cut`: a title of `"a\x07b" + "c" * 300` gives
    `"ab" + "c" * 198`. A description of `"x\ny"` gives `"x y"`. A description of 1500
    characters keeps 1000.
  - `test_skills_and_tags_are_cut`: 25 skills, each with 25 tags, a 300-character `id` and
    `name` and a 1500-character `description`, keep 20 skills of 20 tags, with `id` and `name` at
    200 and `description` at 1000.
  - `test_a_title_of_control_characters_is_none`: `title="\x01\x02"` gives `title is None`.
  - `test_a_name_must_be_a_slug`: `name="Not A Slug"` and `backend="a b"` each raise
    `ValidationError`.
  - `test_params_are_plain_text`: `params={"host": SecretStr("x")}` raises. `params={"host":
    "env://HOME"}` keeps `"env://HOME"`.
  - `test_sources_refuse_a_shared_name_or_namespace`: two sources `cat`/`cat-ns` and
    `cat`/`other` raise `ValueError`, and so do `a`/`ns` and `b`/`ns`.
  - `test_a_source_never_claims_default`, and `test_a_source_has_tenants_or_none`: `tenants=()`
    raises.
  - `test_an_entry_takes_the_sources_namespace_and_tenants`: `entry_of(LiveSource("cat", "cat",
    ("acme",), ()), LiveAgent(name="x", backend="llm"))` has `namespace == "cat"`, `tenants ==
    ["acme"]`, `enabled`, `accepts is None` and `title == "x"`.
- [ ] **Step 2:** run `pytest tests/test_live.py -v`. Expected: FAIL, no module.
- [ ] **Step 3: Implement** Decided 1 in `kubed/hotline/backends/live.py`. `SLUG` and
  `PARAM_KEY` come from `backends/base.py`, and `AgentSkill` from `domain`.
- [ ] **Step 4:** run `pytest tests/test_live.py -v`. Expected: PASS. Add the Layout row, then
  run the Global Constraints' checks.

### Task 2: The live record (STA-20's record)

**Files:**
- Modify: `kubed/hotline/hub/records.py` (`LIVE_MAX`, `live_agents_key`, `live_agents_topic`,
  `LiveRecords`), `kubed/hotline/hub/__init__.py` (export `LiveRecords`),
  `kubed/hotline/components.py` (`mcp.singleton(LiveRecords)`), `AGENTS.md` (the key invariant
  "Only `domain.tenant_key` formats a `t:` segment" names `live_agents_key`'s `l:<source>:agents`
  beside `b:<backend>:`, because a source belongs to the config, not to a tenant)
- Create: `tests/test_live_records.py`

**Interfaces:**
- Consumes: `LiveAgent` (Task 1).
- Produces: `LiveRecords.replace(source, agents) -> bool`, `LiveRecords.read(source) ->
  tuple[LiveAgent, ...]`, `live_agents_key(source) -> str`, `live_agents_topic(source) -> str`
  and `LIVE_MAX` (Decided 2).

**Seams:**
- **`LiveRecords`**, through the `engine` fixture (memory, and Redis in CI). It catches a set
  that merges or loses entries, a TTL, a refused set that writes, a repeat write that notifies,
  and a mixed set under a race.
- **`live_agents_key`**: it catches a non-slug source taken into a key.

- [ ] **Step 1: Write the failing tests** in `tests/test_live_records.py`:
  - `test_a_set_is_replaced_whole_and_read`: replace `[a, b]`, then `[c]`; `read` gives `(c,)`.
    `read` of a source never written gives `()`.
  - `test_the_record_has_no_expiry`: the stored key `live_agents_key("cat")` has no TTL (read
    it as `tests.fakes.seconds_left` does).
  - `test_a_set_over_live_max_is_refused_whole`: 501 agents raise `ValueError`, and `read` still
    gives the set before.
  - `test_a_name_twice_is_refused_whole`: the same.
  - `test_a_write_notifies_once_and_a_repeat_not_at_all`: a listener on
    `live_agents_topic("cat")` hears one message for `replace(cat, [a])`, which returns `True`,
    and none for a second `replace(cat, [a])`, which returns `False`.
  - `test_two_replaces_race_and_one_set_wins_whole` (the `racy` fixture): `[a, b]` and `[c, d]`
    run concurrently, and `read` gives one of the two whole.
  - `test_a_source_that_is_not_a_slug_has_no_key`: `live_agents_key("a:b")` raises `ValueError`.
- [ ] **Step 2:** run `pytest tests/test_live_records.py -v`. Expected: FAIL on import.
- [ ] **Step 3: Implement** Decided 2.
- [ ] **Step 4:** run the file. Expected: PASS. Update `AGENTS.md`'s key invariant, then run the
  Global Constraints' checks.

### Task 3: The registry's live layer and its origins (BCK-39's lookups, BCK-36)

**Files:**
- Modify: `kubed/hotline/backends/base.py` (`BackendConfig.origins`), `kubed/hotline/backends/
  registry.py` (`resolve(..., origins=)`, the live layer), `kubed/hotline/components.py`
  (Decided 5)
- Modify: `tests/test_live.py`
- Spec: `backends.md`: take off the *(proposed)* marks of BCK-27's and BCK-36's live-agent
  clauses. BCK-36's Mismatch keeps its last sentence until #159 reads the field.

**Interfaces:**
- Consumes: Task 1's models.
- Produces: `BackendRegistry(..., sources=)`, `replace_live`, `claimed` and `has_no_inbox`
  (Decided 3); `BackendConfig.origins` and `resolve(..., origins=)` (Decided 4); `LiveSources`
  in the container (Decided 5).

**Seams:**
- **`BackendRegistry`**, built as `tests/test_backends.py` builds it, with a `LiveSources` and an
  `openai_responses` backends entry whose `url` is `https://{host}/v1`. It catches a live agent
  missing from a lookup or from `agents_in`, the wrong tenants, a left-out agent kept, a warning
  repeated on an unchanged set, and a source over a configured namespace.
- **`resolve`**: it catches origins on a configured agent, and origins taken from the URL.
- **`create_app` with `app.override(LiveSources, ...)`**: it catches the container building the
  registry or the notifiers without the sources.

- [ ] **Step 1: Write the failing tests** in `tests/test_live.py`:
  - `test_a_live_agent_is_looked_up_as_a_configured_one`: after `replace_live("cat", [x])`,
    `kind("x", "cat")` is the backends entry's class, `is_resolved` is true, and
    `resolved("x", "cat").name == "x"`. `agents_in("default")` ends with `x`'s entry, after the
    configured ones.
  - `test_a_live_agent_is_in_its_sources_tenants_only`: with `tenants=("acme",)`,
    `agents_in("default")` leaves it out.
  - `test_a_replaced_set_drops_who_left`: then `replace_live("cat", [])`, and
    `resolved("x", "cat")` raises `KeyError`.
  - `test_an_agent_on_an_unknown_backend_is_left_out_once` (caplog): two `replace_live` calls with
    the same set log one WARNING naming `cat` and `x`, and none the second time.
  - `test_a_failed_resolution_is_left_out`: a params key no placeholder uses leaves the agent out,
    and the warning quotes no value.
  - `test_a_live_agents_origins_are_its_sources`: the source's origins are
    `(Origin("https", "api.example.com", 443),)`, and the agent's `params={"host":
    "evil.example.net"}`. Then `resolved(...).origins` equals the source's, and `.url` is
    `https://evil.example.net/v1`.
  - `test_a_reference_in_params_is_text`: `params={"host": "env://HOME"}` fails CFG-3's URL
    check as text and is left out; it is never read (no `ConfigError`, no `UnreadParam`).
  - `test_a_configured_agent_has_no_origins`, and `test_origins_are_refused_on_a_backends_entry`:
    loading a backends entry with `origins` fails, as one with `title` does.
  - `test_a_source_may_not_claim_a_configured_namespace`: a configured agent in `ops` and a
    source claiming `ops` raise `ValueError` at `BackendRegistry(...)`.
  - `test_claimed_and_has_no_inbox`: `claimed == {"cat"}`, `has_no_inbox("cat/anything")` is
    true, `has_no_inbox("default/assistant")` is true for a configured agent, and
    `has_no_inbox("default/alice")` is false.
  - `test_the_container_hands_the_sources_on`: `create_app(...)`, `app.override(LiveSources,
    ...)`; the resolved `BackendRegistry.claimed` and `NotifierRegistry`'s coverage see them.
- [ ] **Step 2:** run `pytest tests/test_live.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** Decided 3 to 5.
- [ ] **Step 4:** run `pytest tests/test_live.py tests/test_backends.py tests/test_jobs.py -v`.
  Expected: PASS. Then run the Global Constraints' checks.

### Task 4: The loader (STA-20's memory)

**Files:**
- Create: `kubed/hotline/hub/live.py`, `tests/test_live_loader.py`
- Modify: `kubed/hotline/hub/__init__.py`, `kubed/hotline/components.py` (`HubComponent`:
  `mcp.singleton(LiveAgents)`, `start`, `stop`), `AGENTS.md` (a Layout row for `hub/live.py`)
- Spec: take the *(proposed)* off STA-20 (`state.md`) and off TNT-4's live-set clause
  (`tenants.md`).

**Interfaces:**
- Consumes: `LiveRecords` (Task 2), `replace_live` (Task 3).
- Produces: `LiveAgents.load(source)`, `start()`, `stop()` and `LIVE_RELOAD` (Decided 6).

**Seams:**
- **The served app** (`tests/served.py`'s `serving`, with `OpenAIMock`), reading its
  `BackendRegistry` from the container and writing through `LiveRecords`. It catches a set not
  loaded before serving, a message not heard, a lost message never made good, a failed load
  that empties a set, and a task left running after the lifespan.

- [ ] **Step 1: Write the failing tests** in `tests/test_live_loader.py`, each with
  `app.override(LiveSources, LiveSources((LiveSource("cat", "cat", None, ()),)))` on the
  `engine` fixture's config:
  - `test_a_stored_set_is_served_before_any_write`: write the set with `LiveRecords.replace` on
    one app, then serve a second app on the same store, with `LIVE_RELOAD` patched to 3600. Its
    registry resolves `cat/x` as soon as `serving` yields.
  - `test_a_replace_is_heard`: while serving, `replace` a new set. `until` the registry resolves
    the new agent.
  - `test_a_lost_message_is_made_good` (`LIVE_RELOAD` patched to 0.2): write the record with
    `Store.update(..., notify=False)`, and `until(..., timeout=2)` the registry has it.
  - `test_a_failed_load_keeps_the_set` (caplog): patch `LiveRecords.read` to raise
    `RuntimeError("secret-host")` after the first load. The set stays, a WARNING names
    `RuntimeError`, and the text has no `secret-host`.
  - `test_a_failed_first_load_still_serves` (`LIVE_RELOAD` patched to 0.2): `read` raises at
    the first load only. The app serves with the source empty, and `until` a later round loads
    the set.
  - `test_the_loader_stops_with_the_server`: after `serving` exits, no task of `LiveAgents` is
    left (`asyncio.all_tasks()`).
- [ ] **Step 2:** run the file. Expected: FAIL on import.
- [ ] **Step 3: Implement** Decided 6.
- [ ] **Step 4:** run the file. Expected: PASS. Take off STA-20's mark, add the Layout row, then
  run the Global Constraints' checks.

### Task 5: A claimed namespace has no inbox (MAIL-42's inbox half)

**Files:**
- Modify: `kubed/hotline/hub/inboxes.py`, `kubed/hotline/hub/records.py` (`_unmailed`),
  `kubed/hotline/hub/directory.py` (`_reaches`), `kubed/hotline/notifiers/registry.py`
  (`claimed`)
- Create: `tests/test_live_claimed.py`
- Modify: `AGENTS.md`: `hub/inboxes.py`'s Layout row and the `Inboxes` and coverage invariants
  name `BackendRegistry.has_no_inbox` where they name `addresses`.
- Spec: `mail.md`: take the *(proposed)* off MAIL-42 and off MAIL-34's and MAIL-41's
  claimed-namespace clauses. Add after MAIL-42: `Mismatch: the code reads no catalog and has no
  catalogs config, so nothing makes the load's checks; the namespaces the sources claim already
  have no inbox.`

**Interfaces:**
- Consumes: `has_no_inbox`, `claimed` (Task 3).
- Produces: `NotifierRegistry(entries, build, *, claimed=frozenset())` (Decided 7).

**Seams:**
- **The `hub` fixture's `Hub`** (`touch`, `accept`), `Directory` (`cards`, `select`,
  `require`), and `TaskRecords` through a task's end, on an app with a source claiming `cat`.
  They catch a name there that gets or keeps an inbox, mail sent to an unknown name there, and
  an outcome mailed to a caller there.
- **`NotifierRegistry.covers`**: it catches a `*/*` glob that covers a claimed name.

- [ ] **Step 1: Write the failing tests** in `tests/test_live_claimed.py`:
  - `test_a_request_named_there_touches_no_inbox`: `hub.touch` with a `Caller` named `cat/alice`
    leaves `Inboxes.exists` false for its identity.
  - `test_an_older_inbox_there_is_reached_no_more`: seed `cat/alice`'s inbox through
    `InboxRecords.touch` before the source is declared, then build the app with it.
    `Directory.cards` and `select` with `*/*` leave it out, and `require("cat/alice")` raises
    `UnknownAgent`.
  - `test_an_unknown_name_there_is_refused_not_mailed`: `hub.accept` to `cat/nobody` raises
    `UnknownAgent`, and no mail task or box is written.
  - `test_no_outcome_is_mailed_to_a_caller_there`: a task whose caller is `cat/alice` ends, and
    `TaskRecords.outcomes` for `cat/alice` is empty.
  - `test_a_glob_covers_no_claimed_name`: `NotifierRegistry([*/* entry], build,
    claimed=frozenset({"cat"})).covers("cat", "x")` is false, and `covers("default", "x")` is
    true.
- [ ] **Step 2:** run the file. Expected: FAIL.
- [ ] **Step 3: Implement** Decided 7.
- [ ] **Step 4:** run `pytest tests/test_live_claimed.py tests/test_inboxes.py
  tests/test_directory.py tests/test_notifiers.py -v`. Expected: PASS. Write the spec and
  `AGENTS.md` lines, then run the Global Constraints' checks.

### Task 6: The directory lists live agents; the catalog doesn't (BCK-39's directory)

**Files:**
- Modify: `kubed/hotline/hub/directory.py` (`cards(..., live=)`), `kubed/hotline/a2a/service.py`
  (`catalog`, `default_agent`)
- Create: `tests/test_live_e2e.py`
- Spec: take the *(proposed)* off the live-agent clauses of MCP-7 and MCP-23 (`mcp-surface.md`), A2A-6
  (`a2a.md`), HTTP-1 (`http.md`) and DOM-1's `name` and `status` (`domain.md`).
- Modify: `AGENTS.md`: the catalog and `default_agent` invariants name `live=False`. Add a
  Learned invariant: **A live agent is looked up only through `BackendRegistry`**, whose memory
  `LiveAgents` fills. No request reads `LiveRecords`, and `A2A.catalog` and
  `A2A.default_agent` read `Directory.cards(..., live=False)`.

**Interfaces:**
- Consumes: Tasks 3 and 4.
- Produces: `Directory.cards(..., live: bool = True)` (Decided 8).

**Seams:**
- **The served app** with a source and `OpenAIMock`, through MCP (`tests/served.py`'s client),
  A2A (`GET /agents/cat/x/.well-known/agent-card.json`, `POST /agents/cat/x/a2a`) and
  `GET /.well-known/ai-catalog.json`. It catches a live agent missing from the index or a
  selection, a send that doesn't reach its backend, and a live agent in Hotline's catalog or as
  the default agent.

- [ ] **Step 1: Write the failing tests** in `tests/test_live_e2e.py`. The config has one
  configured agent, `default/assistant`, and the source `cat` with `cat/x` on the same
  backends entry:
  - `test_a_live_agent_is_listed_and_selected`: `a2a://agents/_index.md` lists `cat/x` as
    online, and `Hotline-Agents: cat/*` lists its tool.
  - `test_no_selection_lists_no_live_tool`: with no `Hotline-Agents`, the `agents` mode's
    `tools/list` has `assistant`'s tool and none for `cat/x`, while `_index.md` and `GET /agents`
    still list `cat/x`.
  - `test_a_star_selection_lists_live_tools`: with `Hotline-Agents: */*`, the `agents` mode's
    `tools/list` has `cat/x`'s tool beside `assistant`'s.
  - `test_a_live_agent_answers`: `send_message(to="cat/x", ...)` completes with the mock's
    answer, and the mock saw one request.
  - `test_the_a2a_door_serves_a_live_agent`: its card answers `200`, and a JSON-RPC
    `SendMessage` completes.
  - `test_the_catalog_and_default_card_never_list_one`: the catalog's entries are
    `assistant`'s alone. `GET /.well-known/agent-card.json` is `assistant`'s card, and with
    `assistant` disabled (`enabled: false`) it is still not `cat/x`'s.
  - `test_health_reports_configured_agents_only`: `GET /health`'s `agents` report has
    `assistant` and no `cat/x`.
  - `test_a_bare_name_stays_in_default`: with the live agent named `assistant` too,
    `to="assistant"` reaches `default/assistant`.
- [ ] **Step 2:** run the file. Expected: the catalog test FAILS. The others may already pass
  after Task 4: keep them, since they hold BCK-39.
- [ ] **Step 3: Implement** Decided 8.
- [ ] **Step 4:** run `pytest tests/test_live_e2e.py tests/test_a2a_catalog.py -v`. Expected:
  PASS. Write the `AGENTS.md` lines, then run the Global Constraints' checks.

### Task 7: An agent that leaves (BCK-39's departure)

**Files:**
- Modify: `kubed/hotline/hub/hub.py` (`NOT_LISTED`, `_gone`, the turn's lookup, `check_job`,
  `job_lapsed`), `tests/test_jobs.py`, `tests/test_hub_turns.py`
- Spec: `backends.md`: take the *(proposed)* off BCK-39 and off BCK-33's and BCK-34's
  live-agent clauses.

**Interfaces:**
- Consumes: `claimed`, `replace_live` (Task 3).
- Produces: `hub.NOT_LISTED` and `Hub._gone(agent) -> str` (Decided 9).

**Seams:**
- **The `hub` fixture's turn** (`Hub.run_turn`, as `tests/test_hub_turns.py` drives it), **its
  check** (`tests/test_jobs.py`'s `check`) and **its job limit** (`Hub.job_lapsed`), with
  `scripted` as the backend. They catch the wrong text for either kind of agent, a turn already
  sent that is cut, and a backend's own `KeyError` read as a departure.

- [ ] **Step 1: Write the failing tests:**
  - In `tests/test_jobs.py`, parametrize `test_a_pending_task_whose_agent_left_the_config_fails`
    over the agent too. A live `cat/x` removed with `replace_live("cat", [])` expects `"the agent
    is no longer listed"`. The configured `assistant` keeps `"the agent's backend failed
    (KeyError)"`. Both run for `check` and for `limit`.
  - In `tests/test_hub_turns.py`:
    - `test_a_turn_of_an_agent_that_left_fails` is parametrized the same way: the task is
      accepted, the agent leaves, then the turn runs. It ends `failed` with the text and no
      pending inputs, and `scripted.sent` is empty.
    - `test_a_turn_already_sent_runs_to_its_end`: `scripted.gate` holds the send, the live agent
      leaves, the gate opens, and the task completes with the scripted result.
    - `test_a_backends_own_keyerror_is_a_backend_failure`: `scripted.raises = KeyError("x")`
      for a live agent still listed gives `"the agent's backend failed (KeyError)"`.
- [ ] **Step 2:** run `pytest tests/test_jobs.py tests/test_hub_turns.py -v`. Expected: the live
  cases FAIL.
- [ ] **Step 3: Implement** Decided 9.
- [ ] **Step 4:** run the two files. Expected: PASS. Take off BCK-39's mark, then run the Global
  Constraints' checks.

### Task 8: Two replicas hear each other (STA-20 across replicas)

**Files:**
- Modify: `tests/test_replicas.py`

**Interfaces:**
- Consumes: Tasks 2 to 4.

**Seams:**
- **Two served apps on one Redis**, as `tests/test_replicas.py` builds them (Redis only:
  AGENTS.md's replica invariant). It catches a set that one replica writes and the other never
  sees, and a lost message never made good.

- [ ] **Step 1: Write the tests:**
  - `test_a_live_set_written_on_one_replica_is_seen_on_the_other`: replica A's `LiveRecords`
    replaces the set, and `until` replica B's registry resolves the agent.
  - `test_a_lost_message_is_made_good_on_the_other_replica` (`LIVE_RELOAD` patched to 0.5):
    write with `Store.update(..., notify=False)`, and B has it within 3 s.
- [ ] **Step 2:** run `HOTLINE_TEST_REDIS_HOST=localhost pytest tests/test_replicas.py -k live -v`
  where a Redis is at hand. Without one they are skipped here, and CI runs them. Expected: PASS.
- [ ] **Step 3:** run the Global Constraints' checks.
