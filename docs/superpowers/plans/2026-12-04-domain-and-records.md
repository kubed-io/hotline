# Domain and Records Implementation Plan

> **History.** Built the task and context records on kubed-mcp's `Store` and `Bus`, and the agent
> cards. SHIPPED in PR #37 (Epic 1, kubed-io/hotline#2, its #4). Its requirements are DOM-1 to
> DOM-10 and STA-1 to STA-5 in the wiki spec. A `reply` field of the task view is `message` (MCP-11,
> DOM-10), and a "peer" is a member. **Do not execute: this plan is history.**

**Goal:** Keep tasks and conversations in kubed-mcp's `Store`, wake waiters through its `Bus`, and serve every configured agent as a card, so any replica can read, wake and list a task (#4).

**Architecture:**
- `hub/records.py` (`TaskRecords`) is the only module that knows a key or a TTL. Every write goes through `Store.update`, and every task write notifies.
- `hub/directory.py` (`Directory`) builds the cards from `BackendRegistry` and makes MCP-9's two agent checks. It never builds a backend.
- kubed-mcp's store built-in registers `Store` and `Bus`. Hotline stops registering stand-ins for them.

**Tech Stack:**
- Python ≥ 3.11, pydantic 2.
- `kubed-mcp[tasks,store]>=0.10.0,<0.11`: `kubed.mcp.store.Store`, `StoreConflict`, and `kubed.mcp.bus.Bus`.
- pytest with pytest-asyncio (`asyncio_mode = "auto"`). Tests run on the memory engine, and on a real Redis (`redis:8`) when `HOTLINE_TEST_REDIS_HOST` is set.

**Spec:** this document's Design section, plus the wiki spec pages pinned by this branch's `wiki` submodule:
- `wiki/superpowers/specs/domain.md`: DOM-1 to DOM-3, DOM-8, DOM-9.
- `wiki/superpowers/specs/state.md`: STA-1 to STA-5.
- `wiki/superpowers/specs/package.md`: PKG-5, PKG-8.
- `wiki/superpowers/specs/mcp-surface.md`: MCP-9's two agent checks, and MCP-7's card fields.
- `wiki/superpowers/specs/mail.md`: MAIL-1, MAIL-2 (the address).

Issue #4's notes are the approved draft: #2 ruled on every open question at 16:55 UTC on 2026-12-04 and approved the spec once #5 merged (#29). There is no separate spec file and no draft spec on this branch. The design below is the notes, checked against `issue-2` after #29. What this plan adds to them is marked **Found**.

---

## Design

### What it settles

**Dependencies (PKG-5, PKG-8).**
- The base dependency becomes `kubed-mcp[tasks,store]>=0.10.0,<0.11`. Both store engines need `kubed-mcp[store]` (`redis`, `burner-redis`). Without it, the memory engine can't be built, and neither can `TaskRecords`.
- `telemetry` stays `kubed-mcp[telemetry]>=0.10.0,<0.11`. `test_packaging` already holds the two ranges equal.
- `scripts/requirements.py` prints each requirement string as written, so the image installs the extras. A test pins it.
- PKG-8 (a clean wheel install has no `pyroscope`) is unchanged. `package.yml` already checks it.

**Stand-ins (`upstream/state.py`).**
- The `Store` and `Bus` protocols and their placeholders are deleted.
- `register_awaited` registers only `Docket`, which #6 deletes.
- Hotline never registers `Store` or `Bus`: kubed-mcp's store built-in (`_StoreComponent`, always on) owns them.
- `records.py` imports `Store` from `kubed.mcp.store` and `Bus` from `kubed.mcp.bus`. Neither is re-exported from `kubed.mcp`. Import them at module level, not under `TYPE_CHECKING`, because the container evaluates `TaskRecords.__init__`'s annotations.

**Addresses (MAIL-1, MAIL-2, #2's ruling 6).**
- **Canonical form.** Every record, every key and every `TaskRecords` argument named `agent` holds `<namespace>/<name>`, always with the namespace (`default/foo`).
- **Two one-line helpers in `config.py`, beside `address()`.** Neither parses anything itself:
  - `canonical(value: str) -> str`, which is `"/".join(address(value))`;
  - `display(namespace: str, name: str) -> str`, which gives the bare `name` in `default` and `namespace/name` otherwise.
- **Where each form goes.**
  - `display` is for messages and for `/health`'s keys. `BackendsComponent.health` uses it in place of its inline expression.
  - `TaskRecords` passes every `agent` argument through `canonical`, so `foo` and `default/foo` reach one key.
  - `create` stores `record.agent` canonicalised.

**Cards (DOM-1 to DOM-3, MCP-7).**
- **`AgentCard`.** It gains `namespace: str = "default"` as its first field. `kind`'s description reads "The backend's kind, or member for a live session."
- **`AgentView` gains `namespace: str`.** **Found:** `AgentView` is `extra="forbid"`, and `AgentView.of` dumps every card field but `metadata`. A card with a `namespace` would fail it. MCP-7 says `list_agents` returns DOM-1's fields except `metadata`, so the view takes the field. It isn't dropped.
- **One card per configured agent.** The fields come from the agent's `AgentEntry` and its resolved config:
  - `namespace` and `name`: the entry's;
  - `title`: `entry.title or entry.name`;
  - `description`: the entry's;
  - `kind`: the resolved config's `kind`;
  - `status`: `online` when `entry.enabled`, otherwise `offline`;
  - `skills`: the entry's. With none, DOM-2's one default: `AgentSkill(id="default", name=title, description=description)`;
  - `capabilities`: the kind class's `capabilities` with `streaming=True`. `push_notifications` stays as the kind gives it: `false` until push is served (#2's ruling 2, DOM-3's amendment);
  - `metadata`: `{"backend_streaming": resolved.stream}` when the resolved config's model has a `stream` field, otherwise `{}`.
- **The registry gets one read.** `BackendRegistry.resolved(name, namespace="default") -> BackendConfig` returns the resolved config, or raises `KeyError`. It is the only `backends/` change, and it is written against #29's merged registry. The `Directory` also uses `.agents` and `.kind()`. It never calls `.line()`, which builds a backend.

**Directory (MCP-9's agent checks).**
- **`cards(*, status="online", kind=None)`** returns cards in config order. `status="all"` keeps every card. `kind` keeps the cards of that kind.
- **`card(agent)`** takes an address. A bare name means `default`. The parameter is renamed from `name` to `agent`. No caller passes it by keyword yet.
- **`require(agent)`** is `card(agent)`, plus a check that the agent's status is `online`.
- **The refusals, with MCP-9's texts:**
  - `UnknownAgent`: `Unknown agent '<display>'. Available agents: <a, b>. Call list_agents to inspect.`
    - `<display>` is `display(*address(agent))`.
    - The list is the display form of every agent `cards()` returns by default, the online ones, in config order: the agents a message can reach. With none it reads `Available agents: none.`
  - `AgentOffline`: `Agent '<display>' is currently offline.`
- Reading stays `async`, because Epic 2 adds members to the directory.

**Records (STA-1 to STA-5).**
- **Keys.** They are the skeleton's key functions, unchanged. TTLs are in seconds, from `HubSettings`:

  | Key | Value | `ttl` |
  |---|---|---|
  | `task:<task_id>` | `TaskRecord` as JSON (`model_dump(mode="json")`) | `task_ttl`, on every write |
  | `ctx:<caller>:<ns>/<name>:<context_id>` | `ContextRecord` | `context_ttl`, on every write |
  | `idx:caller:<caller>` | `[[task_id, created_at], …]`, newest first, at most `CALLER_INDEX_MAX` (500) | `task_ttl` |
  | `idx:ctx:<caller>:<ns>/<name>:<context_id>` | `[task_id, …]`, newest first, at most `CONTEXT_INDEX_MAX` (100) | `context_ttl` |

- **`create(record)` (STA-2 as amended by #2's ruling 1, and STA-3).**
  - It calls `Store.update(task_key, fn, create=True, ttl=task_ttl, notify=True)`.
  - `fn(None)` writes the record. `fn(existing)` returns `Store.KEEP`, and `create` returns the record already there. This is STA-10's carried id: a redelivered or racing create never overwrites a task.
  - The returned record comes from what the mutator saw, captured in the closure. That way the result doesn't depend on what `update` returns for `KEEP`.
  - Then it adds the id to both indexes, whether it created the record or found it. **Found:** the index keys come from the record it **returns**, never from the argument, so a losing racer can't index the task under its own caller. The index mutators drop any existing entry for that id first, so a create that died between the record and its indexes heals on the retry.
- **The index update** is one helper, `_prepend(key, entry, cap, ttl)`, used by both indexes:
  1. Outside the mutator, read the index with `get`, then `get_many` its tasks' keys, and collect the ids that read `None`: the **dead** set.
  2. Inside `Store.update(key, fn, create=True, ttl=ttl)`:
     - drop the entries whose id is dead or is the new id;
     - prepend the new entry;
     - cut to `cap`.
  3. **Found:** the mutator drops only the ids known to be dead. It never keeps only a snapshot of the live ones, so an entry a racing writer prepended meanwhile survives.
  4. `cap` is read from the module global at call time, so a test can lower it.
  5. Index writes don't notify.
- **`update(task_id, change)`.**
  - It calls `Store.update(task_key, fn, ttl=task_ttl, notify=True)`.
  - `fn` validates the stored JSON into a `TaskRecord` and calls `change`.
    - A `None` from `change` maps to `Store.KEEP`.
    - Otherwise `fn` writes the new record with `version = old.version + 1` and `updated_at = utc_now()`.
  - It returns the record as stored after the call: the written one, or, for a `None` change, the one `change` saw.
  - It returns `None` when there is no task.
  - `change` must be pure, because it may rerun.
  - `StoreConflict` and `StoreUnavailable` propagate.
- **`progress(task_id, text)`** is an `update` that sets `status_message=text` only while the state is `working`. Otherwise it returns `None`, and nothing is written.
- **`wait(task_id, *, after, timeout)` (STA-5).**
  - A missing task returns `None` at once.
  - Otherwise it returns `await bus.wait_for(changed_topic(task_id), check, timeout=timeout)`.
    - `check` reads the record. It returns the record when `version > after`, or when the state is in `TERMINAL_STATES | INTERRUPTED_STATES`. Otherwise it returns `None`.
  - On a `None` from `wait_for` (a timeout: 0.10 makes no final check), it returns `await get(task_id)`.
  - The store notifies `<prefix>:bus:changed:<key>`, and `changed_topic` gives `changed:task:<id>`. A test proves the two meet on both engines, by timing: a wake must arrive well before the timeout.
- **`list(caller, query)` (STA-1, STA-3; A2A-13's paging).**
  - **Read.** It reads the caller index, or the context index when `query.context_id` is given, then `get_many`. Missing tasks are dropped.
  - **Filter.** It keeps the records with `caller == caller`, `agent == canonical(query.agent)`, and the given `context_id` and `state`.
  - **Sort** newest first, by `(created_at, task_id)` descending.
  - **`total`** is the number of matches.
  - **`page_size`** is clamped to `[1, CALLER_INDEX_MAX]`.
  - **`next_page_token`** is opaque: base64url of the JSON `[created_at, task_id]` of the last task served, and `""` when nothing follows. The next page holds the matches after that key in the sort order. So a page still continues when the task its token names has expired.
  - **A malformed token** raises `InvalidRequest("page_token is not one this server issued")`.
- **Timestamps sort as text.** **Found:** `utc_now()` uses `isoformat()`, which leaves out the fraction when the microseconds are zero, so `…05Z` sorts after `…05.1Z`. `utc_now()` takes `timespec="microseconds"`, so every timestamp has one width. `list` sorts on the string.
- **Contexts.**
  - `context(caller, agent, context_id)` reads `ctx:` and validates it, or returns `None`.
  - `put_context(caller, agent, context_id, record)` writes through `Store.update(create=True, ttl=context_ttl)`. The mutator returns the new record whatever was there.
  - `forget_context(caller, agent, context_id)` deletes the context record and its index.
- **No `Store.keys()`** anywhere in `kubed/` (STA-4). A test greps for it.

**CI (#2's ruling 3).**
- A separate commit adds a `redis:8` service, with `redis-cli ping` health checks, to `.github/workflows/test.yml`. It also sets `HOTLINE_TEST_REDIS_HOST`/`HOTLINE_TEST_REDIS_PORT` on the `Test` step.
- The Redis tests skip locally when the variables are unset.
- A test in `test_packaging` holds the service and the variables, so a dropped Redis leg goes red instead of skipping quietly.
- **If the code agent can't push the workflow change, it says so on the PR, and Dr K adds the commit.**

**This PR edits the spec pages (Task 7).** They live in the `wiki/` submodule, and the job commits them to the wiki's `issue-4` branch. They go live when the family PR merges, as #3's and #5's did.

### Spec amendments (Task 7 applies them)

- **STA-2 (#2's ruling 1):** "Creation is `Store.update(create=True)`: it writes only when the key is absent, and otherwise returns the record already there, so a redelivered create (STA-10) never overwrites a task."
- **DOM-3 (#2's ruling 2):** "`push_notifications` is `false` until push is served (A2A-17, Epic 2)."
- **The store's config (CFG-4's drift, #3's notes):**
  - `state.md` line 6: one `store.url` becomes the `store` section (`engine`: `memory` | `redis`) and the `redis` section.
  - `state.md` line 13: `memory://` becomes the memory engine.
  - STA-15: "With `store.engine: redis`, an unreachable Redis fails the boot (STO-10). Running more than one replica on the memory engine is a misconfiguration; HTTP-1 reports the store's engine so it shows."
  - `package.md`'s first use case, `mail.md` MAIL-14 (line 158) and `members.md` MBR-19 (line 80) are reworded the same way.
  - `http.md` HTTP-1's "the store its scheme" becomes what `/health` actually reports for `store`. Task 7 reads it off a running server.

### Not in this plan

- **#6:**
  - `Docket`, `TasksComponent(concurrency=20)` (CFG-5), `Hub`, turns, and the claim and cancel logic over `TaskRecords.update`;
  - DOM-10's reply text, which is `TaskView.of`'s blank (`MCP-11, DOM-10: kubed-io/hotline#6`), so its mark stays;
  - the rest of MCP-9;
  - MCP-1's caller validation (no whitespace or control characters). The store refuses them in a key with `ValueError`, and `TaskRecords` lets that propagate.
- **#7:** `default_agent` through `config.address()`, and the A2A cards from the `Directory`.
- **Selections (MCP-23, MCP-24):** what `UnknownAgent` lists for a caller with a selection is #6's.

## Global Constraints

- **Install** with `pip install -e ".[test,build]"` before running anything, and again after Task 1 changes the dependency. Backends are entry points, and the store engines are the `store` extra.
- **The gate.** Every task ends with it, and every command must pass: CI's `Lint / Ruff` and `Test`, plus AGENTS.md's two generators. Run `ruff format .` first.
  ```bash
  ruff check . && ruff format --check . && pytest \
    && python scripts/generate_wiki.py --check \
    && python -m kubed.mcp.generate kubed.hotline.main:create_app --check
  ```
  When a generator's `--check` fails because of this PR's change (Task 2's `AgentView`), run it without `--check` (`generate_wiki.py`) or with `--write` (`kubed.mcp.generate`), and commit what it writes in that task. `generated/config.schema.json` must not change. If it does, stop and say why in the PR.
- **Python 3.11 floor.** Every module starts with `from __future__ import annotations`. 88 columns.
- **No new module under `kubed/`, and no new subpackage.** New tests go in `tests/test_records.py` and `tests/test_directory.py`.
- **Imports.**
  - `Store`/`StoreConflict` come from `kubed.mcp.store`, and `Bus` from `kubed.mcp.bus`.
  - `config.py` and `components.py`'s top import no FastMCP (`test_schema_loads_no_fastmcp`).
  - `domain/` imports nothing from `kubed.mcp`.
- **`hub/records.py` is the only module that builds a key or reads a TTL.** No module calls `Store.keys()`.
- **An address is canonicalised only through `config.address()`**, through `canonical`/`display`. No second split on `/`.
- **Filling a blank deletes its `raise NotImplementedError(...)`.** `_ISSUE` goes with the last one in each file. When the plan is done, `grep -rn "hotline#4\|quick-mcp#110\|quick-mcp#112" kubed/` prints nothing.
- **kubed-mcp's behaviour is read off v0.10.0** by #4's notes. Where a test depends on one fact, run it first. The facts: `update`'s return for a missing key, `KEEP`, `wait_for`'s timeout, the notify channel, and the store section's `prefix`. If the real behaviour differs, keep the behaviour this plan pins, adapt the call, and say so in the PR. Never loosen an assertion.
- **Refusal texts** are MCP-9's, exactly as written above. Error text never quotes a caller's value beyond the agent address it asked for.
- **The PR takes the `no changelog` label** (#2's ruling 5). Nothing reaches a user until #6.
- **Public repository:** `example.com` hosts only.

## Review Focus

1. **The same conversation addressed two ways.** `foo` and `default/foo` must read and write one context record and one index, and `list` must find the same tasks under both. Task 4: `test_a_bare_name_and_its_default_address_are_one_agent`.
2. **A redelivered create racing the first.** Two concurrent `create`s of one `task_id` with different bodies must both return the first writer's record, at `version` 0. The caller index must hold the id once. Task 4: `test_racing_creates_keep_one_record`.
3. **A burst of new tasks for one caller.** Eight concurrent `create`s must leave all eight ids in the caller index: pruning drops only tasks known dead, never a racing writer's entry. Task 4: `test_concurrent_creates_lose_no_index_entry`.
4. **A wait on a task that doesn't exist, or one already finished.** It must return at once (`None`, or the record), not after `timeout`. Task 5: `test_wait_returns_at_once_when_there_is_nothing_to_wait_for`.
5. **Paging while tasks expire.** A second page must continue when the task its token named has expired, and a token the server never issued must fail as `InvalidRequest`. Task 6: `test_a_page_continues_past_an_expired_task`, `test_a_forged_page_token_is_refused`.

---

### Task 1: Depend on kubed-mcp's store, and drop the `Store` and `Bus` stand-ins (PKG-5)

**Files:**
- Modify: `pyproject.toml:31` (the base dependency)
- Modify: `kubed/hotline/upstream/state.py` (delete `Store`, `Bus` and their placeholders; docstring), `kubed/hotline/upstream/__init__.py` (drop the two bullets)
- Modify: `kubed/hotline/hub/records.py:11` (imports only), `kubed/hotline/components.py:90-106` (`HubComponent` docstring)
- Test: `tests/test_packaging.py`, `tests/test_skeleton.py:175-178`

**Interfaces:**
- Produces: `TaskRecords(store: kubed.mcp.store.Store, bus: kubed.mcp.bus.Bus, settings: HubSettings)`, built by the container from kubed-mcp's own registrations. `upstream.state` exports `Docket` and `register_awaited`, which registers `Docket` only.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_packaging.py
def test_the_base_dependency_carries_the_store_and_tasks_extras() -> None:
    base = _named(_project()["dependencies"], "kubed-mcp")
    assert {"tasks", "store"} <= base.extras


def test_requirements_script_keeps_the_base_extras() -> None:
    deps = requirements.runtime(requirements.read(PYPROJECT), [])
    assert "kubed-mcp[tasks,store]>=0.10.0,<0.11" in deps
```

```python
# tests/test_skeleton.py: test_everything_the_container_builds_resolves
from kubed.mcp.bus import Bus
from kubed.mcp.store import Store

    for key in (Store, Bus, BackendRegistry, TaskRecords, Turns, Directory, Hub, A2A):
        assert isinstance(await mcp.resolve(key), key)
    records = await mcp.resolve(TaskRecords)
    assert records._store is await mcp.resolve(Store)
    assert records._bus is await mcp.resolve(Bus)
```

- [ ] **Step 2: Run them.** `pytest tests/test_packaging.py tests/test_skeleton.py -v`. Expected: FAIL. The extras are missing, and `TaskRecords` holds the `_Awaited` placeholders.
- [ ] **Step 3: Implement.**
  - `"kubed-mcp[tasks,store]>=0.10.0,<0.11"`. Extend the comment above it by one line: the store engines and Docket come with these extras (PKG-5). Then reinstall.
  - Delete `Store`, `Bus`, `Json` and the unused imports from `upstream/state.py`. `register_awaited` keeps only the `Docket` line. The module docstring names only `Docket` (QUE-2) and #6.
  - `records.py` imports `from kubed.mcp.bus import Bus` and `from kubed.mcp.store import Store`.
  - The `HubComponent` docstring says the `Store` and `Bus` are kubed-mcp's store built-in's, and that the component registers only `Docket`'s placeholder, until #6.
- [ ] **Step 4: Run** `pytest tests/test_packaging.py tests/test_skeleton.py -v`, then the gate. Expected: PASS, and `generated/` unchanged.
- [ ] **Step 5: Commit.** `git commit -m "feat: depend on kubed-mcp[tasks,store] and take its Store and Bus (#4)"`

---

### Task 2: Addresses and cards: `canonical`, `display`, `AgentCard.namespace`, `AgentView.namespace`, `BackendRegistry.resolved`

**Files:**
- Modify: `kubed/hotline/config.py` (two helpers after `address`)
- Modify: `kubed/hotline/components.py:70-87` (`health` uses `display`)
- Modify: `kubed/hotline/domain/cards.py` (`namespace`; `kind`'s description), `kubed/hotline/domain/ids.py` (`utc_now`'s fixed width)
- Modify: `kubed/hotline/views.py:24-35` (`AgentView.namespace`)
- Modify: `kubed/hotline/backends/registry.py` (`resolved`)
- Test: `tests/test_config.py`, `tests/test_domain.py`, `tests/test_backends.py`

**Interfaces:**
- Produces:
  - `config.canonical(value: str) -> str` and `config.display(namespace: str, name: str) -> str`;
  - `AgentCard.namespace: str = "default"` and `AgentView.namespace: str`;
  - `BackendRegistry.resolved(name: str, namespace: str = "default") -> BackendConfig`, raising `KeyError`;
  - `utc_now()`, always `YYYY-MM-DDTHH:MM:SS.ffffffZ`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_config.py
@pytest.mark.parametrize(
    ("value", "expected"),
    [("foo", "default/foo"), ("default/foo", "default/foo"), ("ops/foo", "ops/foo"),
     ("a/b/c", "a/b/c"), ("", "default/")],
)
def test_canonical_is_address_joined(value: str, expected: str) -> None:
    assert canonical(value) == expected
    assert canonical(canonical(value)) == expected


def test_display_drops_only_the_default_namespace() -> None:
    assert (display("default", "foo"), display("ops", "foo")) == ("foo", "ops/foo")
```

```python
# tests/test_domain.py
def test_a_card_has_a_namespace_and_its_view_keeps_it() -> None:
    card = AgentCard(name="a", title="A", description="d", kind="openai_responses",
                     status="online", skills=[])
    assert card.namespace == "default"
    view = AgentView.of(card.model_copy(update={"namespace": "ops"}))
    assert view.namespace == "ops"


def test_utc_now_has_one_width() -> None:
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", utc_now())
```

```python
# tests/test_backends.py, beside the hand-built registry test (line ~170)
def test_the_registry_gives_an_agents_resolved_config_unbuilt() -> None:
    # The same EchoConfig/AgentEntry as that test; build is a function that fails
    # the test if called.
    ...
    assert registry.resolved("echo").shout is True
    assert registry.resolved("echo").name == "echo"
    with pytest.raises(KeyError):
        registry.resolved("echo", "ops")
```

`tests/test_skeleton.py`'s two `/health` tests stay as they are: they pin `display` through `health`.

- [ ] **Step 2: Run them.** `pytest tests/test_config.py tests/test_domain.py tests/test_backends.py -v`. Expected: FAIL on the imports and on the missing fields.
- [ ] **Step 3: Implement** the signatures above.
  - `canonical` is `"/".join(address(value))`.
  - `health` keys each agent with `display(agent.namespace, agent.name)`.
  - `utc_now` is `datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")`.
  - `resolved` reads `self._agents[(namespace, name)][1]`.
- [ ] **Step 4: Run** the tests, then the gate.
  - `generate_wiki.py --check` or `kubed.mcp.generate --check` may now fail on the view's new field. Regenerate as the Global Constraints say, and commit the result here.
  - `generated/config.schema.json` stays unchanged.
- [ ] **Step 5: Commit.** `git commit -m "feat: an agent's canonical and display address, and its card's namespace (#4)"`

---

### Task 3: The directory: cards and MCP-9's agent checks (DOM-1 to DOM-3)

**Files:**
- Modify: `kubed/hotline/hub/directory.py` (fill the three blanks; `name` → `agent`)
- Test: `tests/test_directory.py` (new)

**Interfaces:**
- Consumes: `BackendRegistry.agents`, `.kind(name, namespace)` and `.resolved(name, namespace)`; `config.address`/`display`; `UnknownAgent` and `AgentOffline`.
- Produces:
  - `Directory.cards(*, status: AgentStatus | Literal["all"] = "online", kind: str | None = None) -> list[AgentCard]`;
  - `Directory.card(agent: str) -> AgentCard`;
  - `Directory.require(agent: str) -> AgentCard`.

  `list_agents` and `GET /agents` already call `cards`, and #6's `Hub.accept` calls `require`.

- [ ] **Step 1: Write the failing tests.** Two ways to build a directory:
  - `create_app({"backends": …, "agents": …})` then `await mcp.resolve(Directory)`, for the default kind;
  - by hand, for a kind added with `with BACKENDS.add("plain", PlainBackend):`. `BackendRegistry(backends, agents, discover(), build=_never)`, where `_never` fails the test, then `Directory(registry)`. `PlainBackend` declares `capabilities = AgentCapabilities(streaming=False, approvals=False)` and a config with no `stream`.

  The tests and their assertions:
  - `test_cards_are_in_config_order_and_filtered`, over `assistant` (online), `reviewer` (disabled) and `ops/assistant`:
    - `cards()` gives `[default/assistant, ops/assistant]`;
    - `cards(status="all")` gives all three in config order;
    - `cards(status="offline")` gives `[reviewer]`;
    - `cards(status="busy") == []`;
    - `cards(kind="openai_responses")` gives the online two;
    - `cards(kind="nope") == []`.
  - `test_a_card_is_dom_1s`, on `assistant` with `stream: true` on its backend and no `title`:
    - `title == "assistant"`;
    - `namespace == "default"`;
    - `kind == "openai_responses"`;
    - `skills == [AgentSkill(id="default", name="assistant", description=<its description>)]`;
    - `capabilities == AgentCapabilities(streaming=True, multi_turn=True, approvals=True, push_notifications=False)`;
    - `metadata == {"backend_streaming": True}`.
  - `test_configured_skills_replace_the_default`: an entry with one skill gives exactly that skill.
  - `test_streaming_is_offered_whatever_the_kind_does`: with `PlainBackend`:
    - `capabilities.streaming is True`;
    - `capabilities.approvals is False`;
    - `metadata == {}`;
    - `_never` was not called.
  - `test_card_takes_an_address`, parametrized over `"assistant"`, `"default/assistant"` and `"ops/assistant"`: each card has the namespace and name asked for.
  - `test_an_unknown_agent_names_the_available_ones`, parametrized over `"nope"`, `"ops/nope"`, `"a/b/assistant"` and `""`. Each raises `UnknownAgent`, and `str(exc)` is exactly `f"Unknown agent '{shown}'. Available agents: assistant, ops/assistant. Call list_agents to inspect."`. `shown` is `nope`, `ops/nope`, `a/b/assistant` and `` respectively.
  - `test_with_no_agent_online_none_is_available`: a config whose only agent is disabled. `card("x")`'s text ends `Available agents: none. Call list_agents to inspect.`
  - `test_require_refuses_an_offline_agent`: `require("reviewer")` raises `AgentOffline("Agent 'reviewer' is currently offline.")`, while `card("reviewer").status == "offline"` doesn't raise. `require("ops/assistant")` returns the card.
  - `test_list_agents_and_the_roster_serve_the_cards`, through the `mcp` and `http` fixtures:
    - the `list_agents` tool's structured content holds `assistant` with `namespace: "default"`;
    - `GET /agents` holds both agents.
- [ ] **Step 2: Run them.** `pytest tests/test_directory.py -v`. Expected: FAIL with `NotImplementedError: DOM-1 to DOM-3: kubed-io/hotline#4`.
- [ ] **Step 3: Implement** the three methods, as the Design says.
  - A private `_card(entry: AgentEntry) -> AgentCard` builds one card. `cards` maps it over `registry.agents` and filters the result.
  - `card` finds the entry whose `(namespace, name) == address(agent)`.
  - Delete `_ISSUE`.
- [ ] **Step 4: Run** `pytest tests/test_directory.py tests/test_skeleton.py -v`, then the gate. Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -m "feat: the directory serves each configured agent's card and refuses unknown and offline agents (#4)"`

---

### Task 4: Task and context records in the store (STA-1 to STA-3)

**Files:**
- Modify: `kubed/hotline/hub/records.py` (`create`, `get`, `update`, `progress`, `context`, `put_context`, `forget_context`, and `_prepend`)
- Modify: `tests/conftest.py` (the engine fixtures)
- Test: `tests/test_records.py` (new)

**Interfaces:**
- Consumes: `Store.update/get/get_many/delete`, `Store.KEEP`; `config.canonical`; `domain.utc_now`, `TaskState`.
- Produces, with the skeleton's signatures, for #6:
  - `create(record) -> TaskRecord`, which returns the record already there when the id exists;
  - `get(task_id) -> TaskRecord | None`;
  - `update(task_id, change) -> TaskRecord | None`;
  - `progress(task_id, text) -> None`;
  - `context(caller, agent, context_id) -> ContextRecord | None`;
  - `put_context(...) -> None` and `forget_context(...) -> None`.

  `agent` may be bare or qualified.
- Produces, for tests: the fixtures in `tests/conftest.py`:
  - `ENGINES`: `["memory", pytest.param("redis", marks=skipif(no HOTLINE_TEST_REDIS_HOST))]`;
  - `engine`, parametrized over `ENGINES`, which returns the config fragment: `{"store": {"engine": e, "prefix": f"hotline-test-{uuid4().hex}"}}`, plus for Redis `{"redis": {"host": $HOTLINE_TEST_REDIS_HOST, "port": int($HOTLINE_TEST_REDIS_PORT or 6379)}}`;
  - `state(engine, **hub)`, a helper that returns `create_app({**engine, "hub": hub, "backends": BACKENDS, "agents": AGENTS})`;
  - `records`, which is `await state(engine).resolve(TaskRecords)`.

  If the Redis engine needs the server's lifespan to connect, enter `mcp.server.http_app()`'s lifespan in the fixture, and say so in the PR. Point `HOTLINE_TEST_REDIS_HOST` only at a throwaway Redis: the tests leave keys under their unique prefix.

- [ ] **Step 1: Write the failing tests.** Every test takes `records` (so it runs on both engines), and builds tasks with a helper `task(**overrides) -> TaskRecord`. The helper's defaults: `new_id("tsk")`, `ctx_1`, `default/assistant`, caller `alice`, `submitted`, and `created_at=updated_at=utc_now()`.
  - `test_create_then_get_round_trips`: `await records.get(t.task_id) == t`, and `await records.get("tsk_missing") is None`.
  - `test_create_returns_the_record_already_there`: a second create with the same id and `state=working` returns the first record, in `submitted` at `version` 0.
  - `test_racing_creates_keep_one_record`: `gather` two creates of one id with different `caller`s. Both results are equal and are one of the two. The winner's caller index (`await store.get(caller_index_key(...))`) lists the id once, and the loser's caller index doesn't exist.
  - `test_update_raises_version_and_updated_at`: `change` sets `turn=1`. The result has `version == 1`, `turn == 1` and a later `updated_at`, and `get` agrees.
  - `test_update_returning_none_writes_nothing`: the result is the record at `version` 0, and `get` still says `version` 0.
  - `test_update_of_a_missing_task_is_none`.
  - `test_racing_writers_lose_no_version`: `gather` eight `update`s, each `turn + 1`. The final `version == 8` and `turn == 8`. Eight racers stay inside the store's ten tries.
  - `test_progress_sets_the_message_only_while_working`: on a `working` task, `status_message == "half"` and `version == 1`. On a `completed` one, both are unchanged.
  - `test_records_expire`: with `state(engine, task_ttl=1, context_ttl=1)`, create a task and `put_context`, wait 2.5 s, then `get` and `context` are `None`.
  - `test_the_caller_index_is_capped`: `monkeypatch.setattr(records_module, "CALLER_INDEX_MAX", 3)`, create five tasks, and the caller index holds the newest three ids, newest first.
  - `test_the_context_index_is_capped`: the same with `CONTEXT_INDEX_MAX = 2`.
  - `test_an_expired_task_is_pruned_on_the_next_create`: create A, `await store.delete(task_key(A))`, create B, and the caller index holds `[B]` only. The context index does too.
  - `test_concurrent_creates_lose_no_index_entry`: `gather` eight creates for `alice`, and the caller index holds all eight ids.
  - `test_contexts_are_per_caller`: after `put_context("alice", "assistant", "ctx_1", rec)`, `context("bob", "assistant", "ctx_1") is None` and `context("alice", …) == rec`.
  - `test_a_bare_name_and_its_default_address_are_one_agent`: `put_context` under `"assistant"` reads back under `"default/assistant"`. A task created with `agent="assistant"` is stored as `default/assistant`.
  - `test_forget_context_drops_the_record_and_its_index`.
  - `test_no_module_lists_store_keys`: no file under `kubed/` matches `re.compile(r"\.keys\(\s*['\"]")` or `store\.keys\(`. This is STA-4.

  Tests that read a raw key take `store = await mcp.resolve(Store)` from the same app. Only `records.py`'s key functions name the key.
- [ ] **Step 2: Run them.** `pytest tests/test_records.py -v`. Expected: FAIL with `NotImplementedError: STA-1, STA-3: kubed-io/hotline#4`, on `memory`. The Redis leg is skipped unless the variables are set.
- [ ] **Step 3: Implement** as the Design says.
  - `_prepend(key: str, entry: Any, *, task_id: str, cap: int, ttl: int) -> None` is the one index writer.
  - JSON goes in as `model_dump(mode="json")` and comes out as `model_validate`.
- [ ] **Step 4: Run** `pytest tests/test_records.py -v`, then the gate. If Docker is at hand, run it once more with a local `redis:8` (`docker run --rm -p 6379:6379 redis:8`, `HOTLINE_TEST_REDIS_HOST=127.0.0.1`). Expected: PASS on both engines.
- [ ] **Step 5: Commit.** `git commit -m "feat: task and context records in kubed-mcp's store, with capped indexes (#4)"`

---

### Task 5: Waiting on a task through the bus (STA-5)

**Files:**
- Modify: `kubed/hotline/hub/records.py` (`wait`)
- Test: `tests/test_records.py`

**Interfaces:**
- Consumes: `Bus.wait_for(topic, check, *, timeout)`; `changed_topic`; `TERMINAL_STATES`, `INTERRUPTED_STATES`.
- Produces: `wait(task_id, *, after: int, timeout: float) -> TaskRecord | None`, for `Hub.wait` (#6).

- [ ] **Step 1: Write the failing tests** (both engines):
  - `test_a_write_wakes_a_waiter_through_the_bus`:
    - start `records.wait(id, after=0, timeout=5)` as a task;
    - after 0.2 s, `update` it;
    - the wait returns the record at `version` 1, in under 2.5 s.
    
    The timing is what proves that the store's notify channel and `changed_topic` meet. Without the wake, it would return after 5 s.
  - `test_a_wait_times_out_with_the_record_as_it_is`: `wait(id, after=0, timeout=0.5)` with no write returns the record at `version` 0, after at least 0.5 s.
  - `test_a_waiter_ignores_a_write_it_has_seen`: `wait(after=1)` on a record at `version` 1, with one `progress` write (to `version` 2) after 0.2 s, returns `version` 2.
  - `test_wait_returns_at_once_when_there_is_nothing_to_wait_for`: each case returns in under 0.5 s with a timeout of 5:
    - a missing id returns `None`;
    - a `completed` task returns that record;
    - an `input_required` task returns that record;
    - a task whose `version` is already past `after` returns that record.
- [ ] **Step 2: Run them.** Expected: FAIL with `NotImplementedError: STA-5`.
- [ ] **Step 3: Implement** as the Design says. The `check` is an inner `async def`. Delete `records.py`'s `_ISSUE` if `list` is already filled. Otherwise Task 6 deletes it.
- [ ] **Step 4: Run** `pytest tests/test_records.py -v`, then the gate. Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -m "feat: wait on a task through kubed-mcp's bus (#4)"`

---

### Task 6: Listing a caller's tasks (STA-1, STA-3)

**Files:**
- Modify: `kubed/hotline/hub/records.py` (`list`; the last blank, so `_ISSUE` goes)
- Test: `tests/test_records.py`

**Interfaces:**
- Consumes: `TaskQuery(agent, context_id, state, page_size, page_token)`; `InvalidRequest`.
- Produces: `list(caller, query) -> TaskPage`, for `Hub.list_tasks` (#7's `ListTasks`).

- [ ] **Step 1: Write the failing tests** (both engines). They use five tasks for `alice`: three for `assistant` in `ctx_1` and `ctx_2`, one for `ops/assistant`, and one in `completed`. There is also one task for `bob`.
  - `test_list_is_newest_first_and_counts_every_match`: `list("alice", TaskQuery(agent="assistant"))` gives `assistant`'s tasks newest first, with `total` equal to their count. `bob`'s task is never among them.
  - `test_list_filters_by_context_and_state`: `context_id="ctx_1"` reads the context index and gives only those tasks. `state="completed"` gives the one.
  - `test_list_takes_a_bare_or_a_qualified_agent`: `agent="assistant"` and `agent="default/assistant"` give equal pages. `agent="ops/assistant"` gives one task.
  - `test_list_pages_by_token`: `page_size=2` over five matches:
    - the pages hold 2, 2 and 1 tasks;
    - every `total` is 5;
    - the last page's `next_page_token == ""`;
    - the pages together are the full list, in order, with no repeats.
  - `test_a_page_continues_past_an_expired_task`: take page 1 (size 2), `store.delete` the last task it served, and page 2 still starts with the next older task.
  - `test_a_forged_page_token_is_refused`: `page_token="nope"` and a base64 token of non-JSON both raise `InvalidRequest("page_token is not one this server issued")`.
  - `test_page_size_is_clamped`: `page_size=0` serves one task.
- [ ] **Step 2: Run them.** Expected: FAIL with `NotImplementedError: STA-3`.
- [ ] **Step 3: Implement** as the Design says. The token helpers are private:
  - `_token(record) -> str`, as `base64.urlsafe_b64encode(json.dumps([created_at, task_id]).encode()).decode()`;
  - `_after(token) -> tuple[str, str]`, which raises `InvalidRequest` on any decode or shape error.
- [ ] **Step 4: Run** `pytest tests/test_records.py -v`, then the gate. Also `grep -rn "hotline#4" kubed/`. Expected: PASS, and the grep prints nothing.
- [ ] **Step 5: Commit.** `git commit -m "feat: list a caller's tasks newest first, by opaque page token (#4)"`

---

### Task 7: Redis in CI, the spec pages, and AGENTS.md

Two commits:
- **A** is the workflow alone, as #2's ruling 3 requires.
- **B** is the guard test, the docs and the wiki.

**Files:**
- Modify (commit A): `.github/workflows/test.yml`
- Modify (commit B):
  - `tests/test_packaging.py`, `AGENTS.md`;
  - `wiki/superpowers/specs/state.md`, `domain.md`, `package.md`, `mail.md`, `members.md`, `http.md` and `mcp-surface.md` (marks only).

- [ ] **Step 1: The workflow (commit A).** In `test.yml`'s `test` job:
  - Add a `redis` service: `image: redis:8`, `ports: ["6379:6379"]`, and `options: --health-cmd "redis-cli ping" --health-interval 5s --health-timeout 3s --health-retries 10`.
  - Add `env: {HOTLINE_TEST_REDIS_HOST: 127.0.0.1, HOTLINE_TEST_REDIS_PORT: "6379"}` on the `Test` step.
  - Rewrite the header comment's first line. The tests no longer need "nothing running beside it". Say that a Redis service runs beside them so the records are tested on a real store.
  - Follow `.github/instructions/github-workflows.instructions.md`: the comments go above the steps, and there's no `${{ }}` in `run:`.

  `git commit -m "ci: run the record tests against a redis:8 service (#4)" -- .github/workflows/test.yml`
  **If the push is refused for the workflow file, say so on the PR and go on: Dr K adds this commit.**
- [ ] **Step 2: The guard test.** `test_ci_runs_the_record_tests_on_redis` in `tests/test_packaging.py` parses `test.yml` with `yaml.safe_load`. It asserts that:
  - `jobs.test.services.redis.image` starts with `redis:8`;
  - the `Test` step's `env` sets `HOTLINE_TEST_REDIS_HOST` and `HOTLINE_TEST_REDIS_PORT`.

  Run it. It passes with commit A, and fails red without it.
- [ ] **Step 3: AGENTS.md's Learned invariants**, three bullets:
  - **Records live in `hub/records.py`.** Only it builds a key or reads a TTL, every write is a `Store.update`, and no module calls `Store.keys()`.
  - **Hotline never registers `Store` or `Bus`.** kubed-mcp's store built-in does. Import them from `kubed.mcp.store` and `kubed.mcp.bus`. A record test takes the `engine` fixture, so it runs on memory and, in CI, on Redis.
  - **An address is canonicalised only through `config.address()`** (`canonical`, `display`). Records and keys hold `<namespace>/<name>`. Messages and `/health` show `display`.
- [ ] **Step 4: The spec amendments** (the Design's list).
  - Each row keeps its number and position.
  - For HTTP-1's store wording, start a server (`create_app({})` in a test session, or `hotline --transport http`) and write what `GET /health`'s `components.store` holds. Don't invent its keys.
  - DOM-1's `kind` already says `member`. Leave it.
- [ ] **Step 5: The *(proposed)* marks.** A row loses its mark when this branch builds all of it.
  - **Drop the mark from:**
    - DOM-1, DOM-2, DOM-3, DOM-8, DOM-9;
    - STA-1 to STA-5;
    - PKG-5, PKG-8.
  - **Keep the mark on:**
    - DOM-10 (#6's `TaskView.of`);
    - MCP-9 (#6 builds the rest);
    - STA-6 to STA-15.
- [ ] **Step 6: Run** the gate. Expected:
  - PASS;
  - `git -C wiki status --short` lists exactly the six spec pages edited, plus `mcp-surface.md` only if a mark moved there;
  - `grep -n "(proposed)" wiki/superpowers/specs/state.md` lists STA-6 to STA-15 only.
- [ ] **Step 7: Commit B.** Commit `tests/test_packaging.py` and `AGENTS.md`: `git commit -m "docs: the records invariants, and a guard that CI tests on Redis (#4)"`. Leave the `wiki/` edits in the working tree. The job commits them to the wiki's `issue-4` branch and moves the submodule pointer in this PR. Don't push the wiki's `master`.

---

## Spec coverage

| Requirement | Task |
|---|---|
| PKG-5 (`kubed-mcp[tasks,store]`), PKG-8 (held by `package.yml`) | 1 |
| Stand-ins out; kubed-mcp's `Store`/`Bus` | 1 |
| MAIL-1/2 canonical and display address; `/health` keys | 2 |
| DOM-1 (`namespace`, `kind`), MCP-7 (`AgentView.namespace`) | 2 |
| DOM-1 to DOM-3 cards; DOM-3 `push_notifications=false` | 3 |
| MCP-9 unknown and offline agent | 3 |
| STA-1 keys and TTLs; STA-2 every write a `Store.update`, create-if-absent | 4 |
| STA-3 indexes, caps, pruning; caller isolation; expiry; racing writers | 4 |
| DOM-8 (`agent` canonical), DOM-9 (keyed by caller and address) | 4 |
| STA-4 no `Store.keys()` | 4 |
| STA-5 wait, topic matching on both engines | 5 |
| STA-1/STA-3 listing; A2A-13's paging shape | 6 |
| Redis in CI (ruling 3); STA-2/DOM-3 amendments; store wording; AGENTS.md | 7 |
