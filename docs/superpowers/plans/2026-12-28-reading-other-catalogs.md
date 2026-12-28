# Reading other servers' AI Catalogs: Implementation Plan (#159)

> **History.** Planned on 2026-12-28 on the branch `issue-159`, against `issue-169`, from #159's
> body, the epic's brief (#169, comment 8140550246) and its answers (comment 8141720111), and the
> spec Dr K approved on the issue. #159 is wave 3 of epic #169. It builds decisions 3 to 8 and 10
> of the epic's plan (`2026-12-27-agents-on-other-servers.md`) where they touch a catalog Hotline
> reads, and fills the live set #189 left empty.
>
> The epic's agent answered both questions:
> - `card-url-placeholder`: a backend's `card_url` is written `"{card}"`, one placeholder and
>   nothing else, and is checked once filled.
> - `catalog-credential`: the catalog has its own `auth` for its read, and the backend entry's
>   `auth` and `headers` go with its agents' requests, each only to the catalog's origin.
>
> It kept my call on names: they come from the entry's `urn:air` identifier, else its
> `displayName`, and no card is read while the catalog is.
>
> Writing the rows against the code settled seven details the approved spec left open:
> - A catalog's `backend` must have `card_url: "{card}"`, or the load fails. Any other `card_url`
>   would leave every agent of the catalog out at each read, with only a warning.
> - At load, a `params` reference that fills a whole-URL placeholder stands for a valid URL
>   (`UNREAD_URL`), since the slug `unread` that stands for it elsewhere is no URL. Its read value
>   is checked when the registry is built (CFG-23).
> - `LiveSource.sender` is `None` for a source that says nothing, and `entry_of` sets the agent
>   setting only when it is a `bool`. A catalog's source always sets it. Without this, #189's live
>   agents on an `openai_responses` entry, whose kind has no `sender`, would stop resolving.
> - The read's timer key is `l:<catalog>:read`, built by `records.live_read_key`, beside
>   `live_agents_key`: a catalog belongs to the config, not to a tenant. STA-1 names it.
> - Every serving replica arms each catalog's timer at its start and every 60 s after. Docket's
>   `add` is a no-op while a task under the key is scheduled or running (pydocket 0.36.3's
>   docstring), so this only restarts a broken chain. A timer of a catalog the running replica
>   doesn't declare reads nothing and arms nothing, so a catalog taken out of the config stops.
> - Epic decision 6 limits cards as well as catalogs. Every card read by the `a2a` backend, a
>   configured agent's too, stops past 1 MiB, the catalog's own limit (BCK-24).
> - An identifier's empty last segment falls back to `displayName`. Two names that end alike in
>   another Hotline's catalog, `default/x` and `team/x`, give one `x`, and the second is skipped.
>   The epic chose these names.
>
> The wiki commit this branch starts from holds unresolved conflict markers in
> `mcp-surface.md`'s MCP-9, from the merge of `main` into `issue-169`. MCP-9 describes the refusal
> whose list this change caps, so I resolved them, keeping both sides: `main`'s text, which the
> code writes, and `issue-169`'s "online: enabled, and resolved (CFG-23)".
>
> The spec rows are this plan's:
> - CFG-24 is new (`config.md`), with clauses in CFG-3, CFG-4, CFG-21 and CFG-23.
> - BCK-40 is new (`backends.md`), with clauses in BCK-24, BCK-25, BCK-27, BCK-36, BCK-37, BCK-38
>   and BCK-39.
> - MAIL-42's load half is marked, and its Mismatch narrowed.
> - MCP-9 is resolved with one clause, and MCP-24 has one.
> - STA-1 (`state.md`) names the new Docket key.
>
> The spec carries no history: this plan holds the order and the decisions.
>
> Built on `issue-159` in seven tasks: the `catalogs` config and the whole-URL placeholder, catalogs
> as live sources, the `a2a` backend's origins, the parse, the reader, the end-to-end tests and the
> docs. **Do not execute: this plan is history.**

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** an operator names another server's AI Catalog in `catalogs`, and its A2A agents appear
in Hotline in the catalog's namespace, reached through the `a2a` backend, and come and go as the
catalog changes.

**Architecture:** the config entry and the pure parse live in `backends/catalog.py`. Each catalog
is a `LiveSource` (#189), built from the config. `Catalogs` (`hub/catalogs.py`) reads one catalog
on a Docket timer, so one replica reads it, and writes the set with `LiveRecords.replace`.
`LiveAgents` (#189) then carries it into every replica's registry. The `a2a` backend picks its
client by the agent's resolved `origins` and `networks`, so a credential never leaves the
catalog's origin.

**Tech Stack:** Python 3.11+, pydantic, httpx2, kubed-mcp's container, `Store` and Docket, pytest.
No new dependency.

**Spec:** the wiki's `superpowers/specs/config.md` (CFG-3, CFG-4, CFG-21, CFG-23, CFG-24),
`backends.md` (BCK-24, BCK-25, BCK-27, BCK-36 to BCK-40), `mail.md` (MAIL-42), `mcp-surface.md`
(MCP-9, MCP-24) and `state.md` (STA-1). STA-20 and A2A-24 hold as they are.

---

## Design

### Decided

1. **The config entry** is `CatalogEntry` in a new `kubed/hotline/backends/catalog.py`
   (`model_config = STRICT`), with every field of CFG-24's table. `name` and `backend` are
   `Field(pattern=SLUG)`, `tenants` is typed as `AgentEntry.tenants` is, and `sender: bool =
   False`. These need more:
   - `url: CatalogUrl`, an `Annotated[str, AfterValidator(...)]` that refuses anything but
     `https` with a host, userinfo and a `{placeholder}`, quoting nothing;
   - `auth: AgentAuth`, as the backends' (`base.py`);
   - `agents: str | None`, checked by `selection.catalog_agents_of`, a new reader beside
     `addresses_of`. Like it, it refuses an alias, a `label:` item and a full address, names an
     item by position, and is cached. The source name is `CATALOG_AGENTS = "catalogs agents"`;
   - `networks: list[str]`, each checked with `ipaddress.ip_network(value, strict=False)`, quoting
     nothing;
   - `every: int = Field(300, ge=30)`;
   - and a `selection` property returning `catalog_agents_of(self.agents)`.

   `HotlineConfig.catalogs: list[CatalogEntry]` is an `Item` with `env="HOTLINE_CATALOGS"` and
   `arg="--catalogs"`. One root validator, `_catalogs_hold_together`, raises CFG-24's refusals
   with these exact texts:
   - `catalogs[{i}] has the name of catalogs[{j}]`
   - `catalogs[{i}] can't be named default`
   - `catalogs[{i}] is named for the namespace of a configured agent`
   - `notifiers[{k}].addresses item {position} names an address in the namespace of catalogs[{i}]`
   - `catalogs[{i}].backend names no backends entry`
   - `catalogs[{i}].backend names a backend whose kind is not a2a`
   - `catalogs[{i}].backend's card_url must be "{card}"`
2. **A whole-URL placeholder** (CFG-3's clause): `base.WHOLE = re.compile(r"^\{(\w+)\}$")`.
   `_http_url` takes `info: ValidationInfo` and returns a value that `WHOLE` matches without
   checking it, but only outside `resolve`'s `{"resolving": True}` context. So a `params` value of
   `"{x}"` that fills one still fails, and Task 1 tests it. In `resolve`, with `read`
   False, a URL field that `WHOLE` matches and whose key's value is a `SecretStr` is filled with
   `UNREAD_URL = "https://unread.invalid/"` (`registry.py`, beside `UNREAD`). Everything else is
   filled as today, and the model's own `AgentUrl` check then judges the filled URL.
3. **The live pieces** (`backends/live.py`, `base.py`, `registry.py`):
   - `LiveSource` gains `networks: tuple[str, ...] = ()` and `sender: bool | None = None`, last,
     so #189's four-field calls still build.
   - `source_of(entry: CatalogEntry) -> LiveSource` (in `catalog.py`) gives `name` and
     `namespace` both as `entry.name`, `tenants` as a tuple or None, `origins=(origin_of(entry.url),)`,
     `networks=tuple(entry.networks)` and `sender=entry.sender`.
   - `BackendConfig.networks: SkipJsonSchema[tuple[str, ...] | None] = None` joins
     `_agents_fields_only_by_resolving`. `resolve(..., networks=None)` sets it as it sets
     `origins`, and `replace_live` passes `networks=declared.networks`.
   - `entry_of` adds `settings={"sender": source.sender}` when `source.sender` is not None.
   - `LiveAgent`'s config is `ConfigDict(extra="ignore", hide_input_in_errors=True, frozen=True)`.
   - `_clean` drops `Cf` beside `Cc`, and takes `limit: int | None`. `_a_strangers_text` cleans
     each `str` value of `params` with no cut.
4. **The unknown agent's list** (`hub/directory.py`): `LIVE_LISTED = 20`. `Directory.unknown`
   keeps every card whose namespace is not in `backends.claimed`, and the first 20 that are, in
   the order `cards` gives. When it drops `n` > 0, `listed` ends `f" and {n} more"`. It is the one
   writer of both MCP-9's and MCP-24's text, and A2A's too.
5. **The `a2a` backend's origins** (`backends/a2a.py`):
   `_credentialed(agent: A2AConfig, url: str) -> bool` is `carries_credentials(url,
   agent.origins if agent.origins is not None else (origin_of(agent.card_url),))`.
   - `_card` and `_rpc` both choose by it: the shared client with `credentials(agent)`, or
     `self._strangers.client(agent.networks or ())` with no credential read.
   - `_card` catches `StrangerRefused` as `_Unread(CARD_UNREAD, "StrangerRefused")`.
   - `_card` reads through `client.stream("GET", ...)`, and past `CARD_MAX = 1_048_576` bytes
     raises `_Unread(CARD_UNREAD, "TooLarge")`, for every agent.
   - `_rpc`'s `transport_failure(exc, quoted=...)` takes the same boolean.
6. **The parse** (`backends/catalog.py`), pure:
   - Constants: `CATALOG_MAX = 1_048_576`, `ENTRIES_MAX = 500` (a test holds it equal to
     `records.LIVE_MAX`), `A2A_CARD = "application/a2a-agent-card+json"` and `NAME_MAX = 63`.
   - `class CatalogUnread(Exception)` carries `kind: str` for the log: `NotJson`, `NotACatalog`,
     `TooLarge`, `HTTP <status>`, or the type of a transport error.
   - `name_of(entry: Mapping[str, Any]) -> str` returns BCK-40's slug: the identifier's segment
     slugged, else the `displayName` slugged, else `""`.
   - `parse_catalog(body: bytes, catalog: CatalogEntry) -> CatalogRead` returns a frozen
     dataclass with `agents: tuple[LiveAgent, ...]` and `skipped: Mapping[str, int]`, whose
     reasons are `type`, `url`, `name`, `unselected`, `taken` and `over`. It raises
     `CatalogUnread` for a document BCK-40 refuses. Every field it hands `LiveAgent` is already
     checked, so `LiveAgent` refuses none.
7. **The reader** (`kubed/hotline/hub/catalogs.py`): `Catalogs(client: httpx2.AsyncClient,
   records: LiveRecords, config: HotlineConfig, docket: Callable[[], Awaitable[Docket]])`,
   registered by `HubComponent` with a lambda for `docket`, as `Jobs` is. `ARM_RETRY = 1.0` and
   `ARM_EVERY = 60.0`.
   - `async read(name: str) -> bool` fetches, parses and replaces. It returns whether it wrote,
     and never raises except on cancellation. A failure is one WARNING, `catalog %s: not read
     (%s)`, with the name and the kind (`CatalogUnread.kind`, `NoCredential`, or the error's
     type). A parse that skipped any logs one INFO line, `catalog %s: skipped %s`, with the name
     and the counts by reason.
   - `_fetch` runs inside one `anyio.fail_after(<backend's timeout>)`. It does
     `client.stream("GET", url, headers={"Accept": "application/ai-catalog+json,
     application/json", **auth_headers(catalog.auth)}, follow_redirects=False)`, takes only a
     `200`, and counts `aiter_bytes()` past `CATALOG_MAX`. A `NoCredential` from `auth_headers`
     is a failure before anything is sent.
   - `async run(name: str)`, the work, returns at once, arming nothing, for a name this replica
     doesn't declare. Otherwise it is `read`, then, in a `finally`, `docket.replace(
     work.read_catalog, when=now + every, key=records.live_read_key(name))(name)`, its own
     failure logged by type. A run re-arms its own key, as `check_job`'s `recheck` does (BCK-33).
   - `async arm()` does `docket.add(work.read_catalog, when=datetime.now(UTC),
     key=live_read_key(name))(name)` for each catalog: a timer due now, so `tests.fakes`'
     `FakeDocket` keeps it only when the key has none, as Docket does. Docket's `add` is a no-op while a task under the key is scheduled or running, so
     this adds only a missing timer, never a second chain.
   - `start()` and `stop()` run one asyncio task, `hotline:catalogs`, while serving, and only when
     there is a catalog. It calls `arm()` every `ARM_RETRY` until Docket resolves, logging nothing
     for `NoScheduler`, then every `ARM_EVERY`. Any other failure is logged by type. Starts are
     counted as `LiveAgents` counts them. `HubComponent.start` starts it after `LiveAgents`, and
     `stop` stops it first.
   - `work.read_catalog(name: str, catalogs: Inject[Catalogs])` calls `catalogs.run(name)` and
     joins `WORK`.
8. **The wiring** (`components.py`): `BackendsComponent` registers `LiveSources(tuple(
   source_of(c) for c in getattr(section, "catalogs", ())))`. #189's tests still override it.

### Global Constraints

- Python 3.11 floor; no 3.12+ syntax. No new dependency. No task changes a file under
  `.github/`.
- Every new key goes through a `records.py` builder. `live_read_key` is the one Docket key, beside
  `live_agents_key`'s record, with neither `t:<tenant>:` nor `b:<backend>:` (STA-1).
- Nothing logs, returns or stores a credential, a catalog's URL or body, or an address a guard
  refused. A config error names a catalog by its position.
- A catalog's agents never reach Hotline's own catalog (A2A-24). #189's `live=False` holds that,
  and Task 6 checks it through a real catalog.
- Each task takes off the *(proposed)* of the clauses it builds, as its step says, and keeps true
  the `AGENTS.md` lines that describe what it changes.
- The checks every task passes:
  - `ruff check .`
  - `ruff format --check .`
  - `pytest` (the Redis cases need `HOTLINE_TEST_REDIS_HOST`; without it they are skipped, and CI
    runs them)
  - `python scripts/generate_wiki.py --check`
  - `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`
  - model-docs' check, `python3 <ultrapowers>/skills/model-docs/scripts/check.py
    wiki/superpowers/specs`: nothing new beyond what the base reports.

### Review Focus

1. **A catalog entry whose `url` is on the catalog's own host but another port or scheme**
   (`https://agents.example.com:8443/...`) is another origin. It gets no credential and goes
   through the guard (Task 3).
2. **A catalog that lists one `urn:air` identifier twice with two versions**, as AI Catalog's own
   example does, keeps the first and skips the second as `taken` (Task 4).
3. **A catalog that answers `200` with an HTML login page** fails as `NotJson`, and the stored set
   stays (Task 5).
4. **A catalog whose read hangs past `timeout`** fails as `TimeoutError`, and the server still
   starts and serves (Tasks 5 and 6).
5. **A stored set written by a newer Hotline with an extra key** still loads on this one (Task 2).

---

### Task 1: The `catalogs` config and the whole-URL placeholder (CFG-24, CFG-3, MAIL-42's load half)

**Files:**
- Create: `kubed/hotline/backends/catalog.py` (`CatalogEntry`, `CatalogUrl`), `tests/test_catalog_config.py`
- Modify: `kubed/hotline/domain/selection.py` (`CATALOG_AGENTS`, `catalog_agents_of`), `kubed/hotline/config.py` (`catalogs`, `_catalogs_hold_together`), `kubed/hotline/backends/base.py` (`WHOLE`, `_http_url`), `kubed/hotline/backends/registry.py` (`UNREAD_URL`, `resolve`)
- Modify: `AGENTS.md`. Add a Layout row for `backends/catalog.py`. Add `catalogs` to the
  `config.py` row's list of the root's sections, and a catalog's `auth.token` to "No validator
  reads a credential".
- Regenerate: `generated/` and the wiki's generated pages
- Spec: take the *(proposed)* off CFG-3's, CFG-4's and BCK-27's clauses and MAIL-42's load half,
  and remove MAIL-42's Mismatch. CFG-24 and CFG-21's clause keep theirs until Task 5 reads a
  catalog.

**Interfaces:**
- Produces: `CatalogEntry` with its `selection` property, `catalog_agents_of(text: str | None) -> Selection`, `HotlineConfig.catalogs` (Decided 1), and `WHOLE` and `UNREAD_URL` (Decided 2).

**Seams:**
- **`create_app({...})`**, as `tests/test_config.py` loads a config, and `load_config` for a file
  with `environ`. It catches a refusal missed, a refusal that quotes a value, a field whose default
  is wrong, and `HOTLINE_CATALOGS` not read.
- **`resolve(entry, backend, read=...)`**: it catches a whole-URL placeholder refused at load, or
  one whose bad literal value loads.

- [ ] **Step 1: Write the failing tests** in `tests/test_catalog_config.py` (`pytestmark =
  pytest.mark.unit`). An `a2a` backend `research-a2a` has `card_url: "{card}"`.
  - `test_a_catalog_loads_with_its_defaults`: `{name: research, url: https://agents.example.com/.well-known/ai-catalog.json, backend: research-a2a}` gives `every == 300`, `networks == []`, `sender is False`, `tenants is None`, `auth.type == "none"`, and a `selection` with no items.
  - `test_catalogs_come_from_the_environment`: `HOTLINE_CATALOGS` holding one entry as JSON loads it.
  - `test_every_is_at_least_30`: `every: 29` fails the load, and `every: 30` loads.
  - `test_a_catalog_url_must_be_https_with_no_userinfo_or_placeholder`: `http://…`, `https://u:p@agents.example.com/x`, `https://{host}/x` and `/x` each fail. No error text holds `u:p` or the URL.
  - `test_a_catalogs_agents_take_no_alias_label_or_full_address`: `agents: "a=research/x"`, `agents: "label:x"` and `agents: "research/x@sub.client"` each fail, naming `item 1`.
  - `test_a_catalogs_name_and_tenants_are_slugs`: `name: "Research"`, `tenants: []` and `tenants: ["Not A Slug"]` each fail.
  - `test_a_bad_network_fails_quoting_nothing`: `networks: ["10.0.0.0/8", "not-a-net"]` fails, and the text holds no `not-a-net`.
  - `test_the_load_refuses_what_cfg_24_lists`, parametrized over Decided 1's seven texts: two catalogs named `research`; one named `default`; an agent `{namespace: research, …}`; a notifier `addresses: research/x`; `backend: nope`; a backend of kind `openai_responses`; an `a2a` backend whose `card_url` is `https://agents.example.com/{name}`. Each failure holds its exact text, and none holds a URL or a token.
  - `test_a_whole_url_placeholder_loads_and_resolves`: a configured agent on `research-a2a` with `params: {card: https://agents.example.com/a/card.json}` loads, and `resolve` gives that `card_url`.
  - `test_a_whole_url_placeholder_from_a_reference_loads_unread`: with `params: {card: env://CARD}` and `CARD` unset, `create_app` loads, and `resolve(..., read=False)` gives `UNREAD_URL`.
  - `test_a_whole_url_placeholder_with_a_bad_literal_fails_naming_the_agent`: `params: {card: not-a-url}`, and `params: {card: "{x}"}`, each fail the load with `agent <name>` and `card_url` in the text, and no value.
- [ ] **Step 2:** run `pytest tests/test_catalog_config.py -v`. Expected: FAIL, no module.
- [ ] **Step 3: Implement** Decided 1 and 2.
- [ ] **Step 4:** run `pytest tests/test_catalog_config.py tests/test_config.py tests/test_backend_urls.py -v`. Expected: PASS.
- [ ] **Step 5:** run `python -m kubed.mcp.generate kubed.hotline.main:create_app --write` and `python scripts/generate_wiki.py`, take off the spec marks, then run the Global Constraints' checks.

### Task 2: Catalogs as sources, and #189's leftovers (BCK-39's clauses, BCK-38's catalog switch, MCP-9's cap)

**Files:**
- Modify: `kubed/hotline/backends/live.py` (Decided 3), `kubed/hotline/backends/catalog.py` (`source_of`), `kubed/hotline/backends/base.py` (`BackendConfig.networks`), `kubed/hotline/backends/registry.py` (`resolve(..., networks=)`, `replace_live`), `kubed/hotline/hub/directory.py` (Decided 4), `kubed/hotline/components.py` (Decided 8)
- Modify: `AGENTS.md`'s `backends/live.py` row: `LiveSource`'s networks and sender, and
  `LiveAgent`'s cleaning of control and format characters, `params` included, with unknown keys
  ignored.
- Test: `tests/test_live.py`, `tests/test_live_claimed.py`
- Spec: take the *(proposed)* off BCK-39's clauses, BCK-38's sentence, and MCP-9's and MCP-24's
  clauses.

**Interfaces:**
- Consumes: `CatalogEntry` (Task 1).
- Produces: `LiveSource.networks` and `LiveSource.sender`, `source_of`, `BackendConfig.networks`, `resolve(..., networks=)` and `LIVE_LISTED`.

**Seams:**
- **`LiveAgent.model_validate`**: it catches an unknown key refused, a `Cf` character kept, and a
  `params` value left uncleaned.
- **`BackendRegistry.replace_live` then `resolved`**, built as `tests/test_live.py` builds it with
  an `a2a` entry whose `card_url` is `"{card}"`. It catches networks or the sender lost on the way
  to the resolved config, and a backend's own `sender: true` winning over a catalog's `false`.
- **`create_app` with a `catalogs` config, then `app.resolve(LiveSources)`**: it catches catalogs
  not made sources.
- **The unknown agent's refusal through `send_message`**, as `tests/test_live_claimed.py` sends
  one. It catches the cap missing, a configured agent cut, and the wrong count.

- [ ] **Step 1: Write the failing tests:**
  - `tests/test_live.py::test_a_live_agent_ignores_keys_it_does_not_know`: `LiveAgent.model_validate({"name": "x", "backend": "b", "icon": "y"})` builds, with no `icon`.
  - `test_format_characters_are_taken_out`: a title and a description holding `"a\u200bb\u202ec"` give `"abc"`. `params={"card": "https://a.example.com/\u200bx"}` gives `"https://a.example.com/x"`.
  - `test_a_catalog_is_a_source`: `source_of` of `{name: research, url: https://agents.example.com:443/c.json, networks: [10.0.0.0/8], sender: true, tenants: [acme]}` has `namespace == "research"`, `origins == (origin_of("https://agents.example.com/"),)`, `networks == ("10.0.0.0/8",)`, `sender is True` and `tenants == ("acme",)`.
  - `test_a_live_agent_carries_its_sources_networks_and_sender`: after `replace_live`, `resolved("x", "research")` has `origins`, `networks == ("10.0.0.0/8",)` and `sender is False`, whatever the backend entry's `sender: true`.
  - `test_a_source_without_a_sender_sets_none`: a `LiveSource` with `sender=None` on an `openai_responses` entry still resolves (#189's case).
  - `test_create_app_makes_each_catalog_a_source`: `(await app.resolve(LiveSources)).named("research").namespace == "research"`.
  - `tests/test_live_claimed.py::test_the_unknown_refusal_names_at_most_20_live_agents`: one configured agent and 25 live ones; the refusal lists the configured agent, 20 live ones in set order, then ` and 5 more.`
- [ ] **Step 2:** run them. Expected: FAIL.
- [ ] **Step 3: Implement** Decided 3, 4 and 8.
- [ ] **Step 4:** run `pytest tests/test_live.py tests/test_live_claimed.py tests/test_live_e2e.py tests/test_directory.py -v`. Expected: PASS. Take off the spec marks, then run the Global Constraints' checks.

### Task 3: The `a2a` backend sends credentials only to a live agent's origins (BCK-24, BCK-25, BCK-36, BCK-37)

**Files:**
- Modify: `kubed/hotline/backends/a2a.py` (Decided 5), `AGENTS.md`: two invariants. The `StrangerClient` one's last sentence says a live agent's URL is now guarded: its card and interface on any other origin go through `StrangerClient.client(agent.networks)`. The `a2a` request one says its client follows `carries_credentials` against the agent's `origins`, its source's for a live agent, else `card_url`'s, for the card read too.
- Test: `tests/test_backend_a2a_card.py`, `tests/test_backend_a2a_send.py`
- Spec: take the *(proposed)* off BCK-24's two clauses, BCK-25's clause, BCK-36's second
  catalog sentence (the `backend` entry's credentials) and BCK-37's `networks` sentence. Remove
  BCK-37's Mismatch. Cut BCK-36's Mismatch to `Mismatch: the code reads no catalog.`, which
  Task 5 removes.

**Interfaces:**
- Consumes: `BackendConfig.origins` (#189) and `BackendConfig.networks` (Task 2).

**Seams:**
- **`A2ABackend.send`**, on an `A2AConfig` made with `resolve(..., origins=, networks=)`. The
  shared client is a `client_for(mock.app)` over `tests/mock_a2a.py`'s `A2AMock`, and the
  `StrangerClient` comes from `tests.stranger.guard`, as
  `test_a2a_backend_e2e.py::test_an_interface_on_another_origin_is_reached_without_credentials`
  builds them. It catches a credential sent to the filled host, a stranger reached around the
  guard, and a refused card that escapes as an exception.

- [ ] **Step 1: Write the failing tests:**
  - `test_a_live_agents_card_on_its_sources_origin_carries_credentials`: origins `https://agents.example.com`, `card_url` on it. The mock sees `Authorization: Bearer <token>` and the `headers` on the card read and on `SendMessage`.
  - `test_a_live_agents_card_on_another_host_gets_no_credential`: `card_url` `https://elsewhere.example.net/card.json`. The read goes through the guard, the shared mock sees nothing, and the guard's written bytes hold no `Authorization` and no header value.
  - `test_another_port_is_another_origin`: `card_url` `https://agents.example.com:8443/card.json` goes through the guard.
  - `test_a_refused_card_fails_the_turn_as_unread`: the guard resolves the stranger host to `10.0.0.5`; the turn fails with `the agent's card could not be read`, and the WARNING names `StrangerRefused`.
  - `test_a_sources_networks_let_a_private_card_through`: the same with `networks=("10.0.0.0/8",)` reads the card.
  - `test_a_configured_agent_still_uses_its_card_urls_origin`: with `origins` None, today's behaviour holds.
  - `test_a_card_past_one_mib_is_not_read`: a configured agent whose mock card is 2 MiB fails its first turn with `the agent's card could not be read`, and the WARNING names `TooLarge`.
- [ ] **Step 2:** run them. Expected: the first fails (no credential on the card read sent through `origins`), and the second sends the token.
- [ ] **Step 3: Implement** Decided 5.
- [ ] **Step 4:** run `pytest tests/test_backend_a2a_card.py tests/test_backend_a2a_send.py tests/test_a2a_backend_e2e.py tests/test_outbound.py -v`. Expected: PASS. Update `AGENTS.md` and the spec, then run the Global Constraints' checks.

### Task 4: The catalog's parse (BCK-40's document, entries and names)

**Files:**
- Modify: `kubed/hotline/backends/catalog.py` (Decided 6)
- Create: `tests/test_catalog_parse.py`

**Interfaces:**
- Consumes: `LiveAgent` (Task 2), `CatalogEntry` (Task 1).
- Produces: `parse_catalog`, `CatalogRead`, `CatalogUnread`, `name_of`, `CATALOG_MAX`, `ENTRIES_MAX`.

**Seams:**
- **`parse_catalog(body, catalog)`**: the whole of BCK-40's document and entry rules. It catches a
  wrong name, a skipped entry taken, a taken one skipped, the wrong order, and text kept
  uncleaned.

- [ ] **Step 1: Write the failing tests** (`pytestmark = pytest.mark.unit`), on documents written
  out as literals:
  - `test_hotlines_own_form_names_by_identifier`: `urn:air:hotline.example.com:default/bubbles:a2a` and `urn:air:hotline.example.com:acme/default/bubbles-2:a2a` give `bubbles` and `bubbles-2`, `params == {"card": <url>}`, `backend == "research-a2a"`, and title and description from `displayName` and `description`.
  - `test_a_plain_identifier_and_display_names_are_slugged`: `urn:air:example.com:research:a2a` gives `research`. An entry with `identifier: "id-1"` and `displayName: " Code  Review!! "` gives `code-review`. A 100-character `displayName` gives 63 characters with no trailing `-`.
  - `test_an_empty_identifier_segment_falls_back_to_the_display_name`: `urn:air:example.com` and `urn:air:example.com:team/:a2a`, each with `displayName: "Otter"`, give `otter`.
  - `test_names_that_end_alike_keep_the_first`: `urn:air:h:default/x:a2a` then `urn:air:h:team/x:a2a` keep the first, and `skipped["taken"] == 1`.
  - `test_a_display_name_that_is_not_text_is_left_out`: `displayName: 5` with a `urn:air` name gives `title is None`, and `description: ["x"]` gives `""`.
  - `test_only_a2a_cards_with_https_urls_are_taken`: the AI Catalog spec's four-entry example takes `research` alone. `http://`, `https://u:p@h/x` and a relative `url` are each skipped as `url`.
  - `test_a_name_taken_twice_keeps_the_first`: two `urn:air:acme.com:finance:agent` entries keep the first `url`, and `skipped["taken"] == 1`.
  - `test_an_entry_with_no_name_is_skipped`: no `identifier` scheme `urn:air:` and no `displayName`, or a `displayName` of `"!!!"`, is `name`.
  - `test_the_agents_selection_filters`: `agents: "research/b*"` takes `bubbles` and skips `alpha` as `unselected`.
  - `test_at_most_500_entries_are_read`: 600 entries give 500 agents and `skipped["over"] == 100`.
  - `test_text_is_cleaned_and_cut`: a `displayName` with `\u200b` and a 1500-character `description` give the cleaned title and 1000 characters.
  - `test_what_is_not_a_catalog_is_refused`: `b"<html>"` raises `CatalogUnread` with kind `NotJson`. `[]`, `{"entries": []}` (no `specVersion`), `{"specVersion": "0.9"}`, `{"specVersion": "v1", "entries": []}` and `{"specVersion": "0.9", "entries": {}}` raise kind `NotACatalog`. `{"specVersion": "1.2", "entries": [], "host": {}}` parses empty.
  - `test_entries_max_is_live_max`: `ENTRIES_MAX == records.LIVE_MAX`.
- [ ] **Step 2:** run `pytest tests/test_catalog_parse.py -v`. Expected: FAIL on import.
- [ ] **Step 3: Implement** Decided 6.
- [ ] **Step 4:** run the file. Expected: PASS. Then run the Global Constraints' checks.

### Task 5: The reader and its timer (BCK-40's read and write)

**Files:**
- Create: `kubed/hotline/hub/catalogs.py` (Decided 7), `tests/test_catalogs.py`
- Modify: `kubed/hotline/hub/records.py` (`live_read_key`), `kubed/hotline/hub/work.py` (`read_catalog`, `WORK`), `kubed/hotline/hub/__init__.py` (export `Catalogs`), `kubed/hotline/components.py` (`HubComponent` registers, starts and stops it)
- Modify: `AGENTS.md`: a Layout row for `hub/catalogs.py`, and `live_read_key`'s `l:<source>:read`
  in the key invariant beside `live_agents_key`.
- Spec: take the *(proposed)* off BCK-40, CFG-24, CFG-21's clause, BCK-36's first catalog
  sentence, CFG-23's catalog bullet, and STA-1's clause and table row. Remove BCK-36's Mismatch.

**Interfaces:**
- Consumes: `parse_catalog` and `CatalogUnread` (Task 4), `LiveRecords.replace` (#189).
- Produces: `Catalogs.read(name) -> bool`, `Catalogs.run(name)`, `Catalogs.arm()`, `Catalogs.start()`, `Catalogs.stop()`, `live_read_key(source) -> str`, `work.read_catalog`.

**Seams:**
- **`Catalogs.read`**, built by `create_app` with `app.override(httpx2.AsyncClient,
  client_for(mock))`, where the mock is a small Starlette app serving the catalog, and the
  `engine` fixture. The stored set is read with `LiveRecords.read`. It catches a failed read that
  writes, a credential sent elsewhere, a body read past the limit, and a log that quotes the URL.
- **`Catalogs.run` and `Catalogs.arm`** over `tests.fakes`' fake Docket (`tests/test_fake_docket.py`
  shows it). It catches a timer not re-armed after a failure, and a second timer per catalog.

- [ ] **Step 1: Write the failing tests** in `tests/test_catalogs.py`:
  - `test_a_read_writes_the_set_and_sends_the_catalogs_own_auth`: the mock sees `Authorization: Bearer cat-token` and `Accept: application/ai-catalog+json, application/json` on `GET /.well-known/ai-catalog.json`, and `read` returns `True` and stores the agents. A second read of the same catalog returns `False`.
  - `test_a_read_that_skips_logs_the_counts`: a catalog with one MCP entry and one agent logs one INFO line naming `research` and `type`, and no URL.
  - `test_a_failed_read_keeps_the_stored_set`, parametrized: a `302`, a `500`, `b"<html>"` and a bad `specVersion`. Each returns `False`, leaves the earlier set, and logs one WARNING naming `research` and the kind, whose text holds no `agents.example.com`.
  - `test_a_body_past_one_mib_is_refused_part_way`: a streamed body of 2 MiB fails as `TooLarge`, and the mock's generator is not drained.
  - `test_a_read_past_its_timeout_fails`: a backend `timeout: 0.2` and a mock that waits 5 s fail as `TimeoutError` within 1 s.
  - `test_a_missing_token_sends_nothing`: `auth.token: env://MISSING` fails as `NoCredential`, and the mock sees no request.
  - `test_run_arms_the_next_read_after_a_failure_too`: `run("research")` against a `500` replaces `live_read_key("research")` at `every` seconds out.
  - `test_arm_adds_one_timer_per_catalog`: two `arm()` calls leave one entry per key in `FakeDocket.timers`.
  - `test_an_undeclared_catalogs_timer_ends`: `run("gone")` sends nothing and arms nothing.
  - `test_read_catalog_is_registered_work`: `work.read_catalog in WORK`.
  - `test_live_read_key_is_the_catalogs`: `live_read_key("research") == "l:research:read"`, and `live_read_key("a:b")` raises `ValueError`.
- [ ] **Step 2:** run `pytest tests/test_catalogs.py -v`. Expected: FAIL on import.
- [ ] **Step 3: Implement** Decided 7.
- [ ] **Step 4:** run `pytest tests/test_catalogs.py tests/test_live_loader.py tests/test_main.py -v`. Expected: PASS. Take off the spec marks, then run the Global Constraints' checks.

### Task 6: End to end, one Hotline reading another's catalog

**Files:**
- Create: `tests/test_catalogs_e2e.py`

**Interfaces:**
- Consumes: everything above, through `tests/served.py`'s `serving`.

**Seams:**
- **The served app**, through `serving` with the MCP client and the HTTP routes, and a mock remote
  that serves a catalog built with `a2a.mapping.catalog_of` (`base_url="https://agents.example.com"`)
  beside `A2AMock`'s cards and JSON-RPC. `StrangerClient` is `tests.stranger.guard`'s. A test
  forces a read with `app.resolve(Catalogs)` then `read`, rather than waiting `every`. It catches
  any break between the read, the store, the loader, the registry, the directory and the backend.

- [ ] **Step 1: Write the tests:**
  - `test_a_catalogs_agent_answers_through_hotline`: the catalog lists `default/bubbles`. `send_message(to="research/bubbles")` returns the mock's answer. The catalog read carried the catalog's token, and the card read and `SendMessage` carried the backend's. `GET /.well-known/ai-catalog.json` of this Hotline lists no `research/` entry.
  - `test_an_agent_added_appears_and_a_removed_one_goes`: the mock adds `default/otter`. After a read, `a2a://agents/_index.md` lists `research/otter`. The mock drops `bubbles`, and after a read a send to `research/bubbles` is the unknown agent's refusal. Neither needs a restart.
  - `test_a_tenants_catalog_is_read`: a catalog built with `tenant="acme"` gives `research/bubbles` in the catalog's `tenants: [acme]`, and none in `default`.
  - `test_a_card_on_another_host_gets_no_credential`: an entry whose `url` is on `cards.example.net` is read through the guard, whose written bytes hold no `Authorization`.
  - `test_two_catalogs_with_one_agent_name_both_answer`: `research/bubbles` and `ops/bubbles` each reach their own mock path.
  - `test_a_catalog_that_is_down_never_stops_the_start`: the mock answers `500` from the start. `serving` starts, a configured agent answers, and an earlier stored set of the catalog is still served.
- [ ] **Step 2:** run `pytest tests/test_catalogs_e2e.py -v`. Expected: PASS. A failure here is a bug in Tasks 1 to 5: fix it in the task's own files, and say which in the commit.
- [ ] **Step 3:** run the Global Constraints' checks.

### Task 7: The docs

**Files:**
- Modify: `wiki/notes/Configuration.notes.md` (a "Catalogs" section: CFG-24's example, the `"{card}"` backend, another Hotline's catalog URL with `?tenant=`, and that its agents are reached at `<name>/<agent>`), `examples/config.yaml` (one catalog and its `a2a` backend, with `env://` references; the test that loads it still passes), `CHANGELOG.md` (`[Unreleased]`: "Hotline reads other servers' AI Catalogs (`catalogs`), and their A2A agents appear in their own namespace."), `wiki/Architecture.md` if it lists the sources of agents.
- Regenerate: the wiki's generated pages.

- [ ] **Step 1:** write the docs. Existing tests cover them: `tests/test_wiki.py`, `tests/test_config.py`'s `EXAMPLE`, `tests/test_epic_e2e.py`'s guard over the shipped texts, and the `--check`s. Add none.
- [ ] **Step 2:** check that no clause of this plan's rows is still *(proposed)*: `grep -n "proposed" wiki/superpowers/specs/config.md wiki/superpowers/specs/backends.md wiki/superpowers/specs/mail.md wiki/superpowers/specs/mcp-surface.md` and `wiki/superpowers/specs/state.md` lists none of the clauses in CFG-3, CFG-4, CFG-21, CFG-23, CFG-24, BCK-24, BCK-25, BCK-27, BCK-36 to BCK-40, MAIL-42, MCP-9, MCP-24 or STA-1 that this plan wrote, and no Mismatch note of BCK-36, BCK-37 or MAIL-42 is left.
- [ ] **Step 3:** run the Global Constraints' checks.

## Size

Seven tasks, one build turn each. Tasks 2 and 3 change shared paths, `resolve` and the `a2a`
backend's choice of client, so their reviews read #189's and #24's tests too.
