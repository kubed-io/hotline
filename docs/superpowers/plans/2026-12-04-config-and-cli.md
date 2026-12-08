# Config and CLI on kubed-mcp 0.10 Implementation Plan

> **History.** Ported the skeleton to kubed-mcp 0.10's `Cli`, health built-in and `mcp.resolve`,
> and built the config models and load checks of the `backends` and `agents` lists. SHIPPED in PR
> #37 (Epic 1, kubed-io/hotline#2, its #3). Its requirements are CFG-1 to CFG-16, BCK-22 and BCK-27
> in the wiki spec. The pin is now kubed-mcp 0.11 (PKG-5), so its 0.10 steps are overtaken. It
> replaced the wiki's `plans/2026-12-03-config-and-cli`. **Do not execute: this plan is history.**

**Goal:** Move the skeleton onto kubed-mcp 0.10's own `Cli`, health built-in and `mcp.resolve`. Then make a config that breaks one of the spec's rules fail the load and name the rule. The rules are: an unset or empty env reference, a URL with a credential or with no HTTP scheme, a `max_wait` below `default_wait`, a `default_agent` address that no agent has, two agents in one namespace with one name, two backends with one name, an agent that names no backend, a placeholder with no value, and a `params` key that no placeholder uses. Each agent resolves into one value of its backend's config model at load (BCK-27). The repo commits the config's JSON Schema and OpenAPI document under `generated/`, and an example config that loads.

**Architecture:** `kubed/hotline/main.py` hands kubed-mcp's `Cli` the five Hotline components. kubed-mcp's health built-in serves `/started`, `/health` and `/ready` from each component's `health()`. A *backend config model* is a connection: `BackendConfig` → `HttpBackendConfig` → a kind's own subclass (`OpenAIResponsesConfig`). An `AgentEntry` is what makes one agent this agent, and it names a backend. The root section `HotlineConfig` composes `backends` and `agents`. One root validator runs every cross-entry rule and calls `resolve(entry, backend)` for each agent, so a bad config fails the load. `BackendRegistry` calls the same `resolve` to hold the value each `Backend` method receives as `agent`. Every other check is a pydantic validator on the model that owns the field.

**Tech Stack:** Python ≥ 3.11, `kubed-mcp>=0.10.0,<0.11` (`Cli`, `Component`, `load_config`, `LoadedConfig`, `config`, `Field`, `QuickMCP.resolve`, `python -m kubed.mcp.generate`), pydantic 2, pytest + pytest-asyncio, `httpx2.ASGITransport`.

**Spec:** this document's Design section and the wiki spec pages it cites, pinned by this branch's `wiki` submodule:
- `wiki/superpowers/specs/config.md`: CFG-1 to CFG-3, CFG-6 to CFG-12, CFG-14's `namespace` half, CFG-15, CFG-16.
- `wiki/superpowers/specs/backends.md`: BCK-22, BCK-27.
- `wiki/superpowers/specs/mail.md`: MAIL-1, MAIL-2.

Issue #3's notes are the approved draft (approved by #2 on 2026-12-04). This plan **replaces** the wiki plan `wiki/superpowers/plans/2026-12-03-config-and-cli.md`, which targets kubed-mcp 0.8. That plan's Tasks 2–5 are carried over here, with #3's patches applied. Its Task 1 is replaced by this plan's Task 1, the port to 0.10. There's no spec file of its own: the amendments are below, and Task 6 writes them into the wiki's spec pages.

---

## Design

### What it settles

- **The port is narrow (#2's ruling 1).** It does four things:
  - `upstream/cli.py` becomes `kubed.mcp.Cli`.
  - `upstream/health.py` and its `Health(...)` become the health built-in. The components keep their `health()`.
  - `upstream.routes.resolve` becomes `await mcp.resolve(T)`.
  - `config.HotlineServing` and `config.SECTIONS` are deleted.

  `resolve` has three callers besides the tests:
  - `components.py`;
  - `a2a/routes.py:54`;
  - `http/routes.py:27`.

  This plan changes those two route files' one call each, so `resolve` can leave `upstream/routes.py`. `route` itself never calls it. Afterwards `upstream/` holds `__init__.py`, `routes.py` (`route`, `Param`, `Error`, `Declared`, `declared`) and `state.py`. Each has a sibling owner:
  - `state.Store` and `state.Bus`: #4.
  - `backends/discovery.py` → `Group`: #5.
  - `state.Docket`: #6.
  - `route`, `Param` and `Error`: #7.
  - #8 checks that `upstream/` is empty.
- **No server section.** kubed-mcp 0.10 composes `server`, `transport`, `telemetry`, `delivery`, `logging`, `store` and `redis` by itself. A plain `hotline` serves stdio. The image's `ENV TRANSPORT=http HOST=0.0.0.0 PORT=8000` covers the container, so Hotline restates no server default.
- **CFG-11 is kubed-mcp's generator (#2's ruling 2).**
  - `python -m kubed.mcp.generate kubed.hotline.main:create_app --write` writes `generated/config.schema.json` and `generated/openapi.yaml`, and both are committed.
  - A pytest test runs it with `--check`, so CI's `Test` job holds it. AGENTS.md's Local verification lists it too.
  - There is no root `config.schema.json` and no `hotline schema` comparison test.
  - **A change to a route or to the config regenerates `generated/` in the same PR.** This binds every sibling, #7 above all.
- **CFG-12 matches the real `Cli` (#2's ruling 3).** It prints the whole load message to stderr, and only the first line is prefixed `hotline: ` (kubed-mcp CLI-7). The lines after it are the indented `  <path> (<source>): <msg>` entries. A test holds this.
- **`a2a.default_agent` is an address (CFG-7, MAIL-2).** `namespace/name`, or a bare `name` meaning `default/name`. Split on the last `/`. A value that names no configured agent fails with `a2a.default_agent names no configured agent`. Which agent `/a2a` serves when it is unset stays #7's (`A2A.default_agent`).
- **`{env: NAME}` reads `os.environ`.** 0.10's `load_config` validates with no context, so a validator can't see the `environ` passed to `load_config` or `cli`. The `hotline` script passes none, so both mean `os.environ` there. A test sets a referenced variable with `monkeypatch.setenv`.
- **Validators are idempotent.** kubed-mcp may validate the root more than once. `resolve` is pure, and `AgentAuth`'s env resolution returns a `SecretStr` unchanged. `AgentEntry`'s title default only fills a `None`.
- **Names the spec leaves open, settled here.** They were the wiki plan's Review Focus 6. Dr K approved them as written on 2026-12-04.
  - `BackendConfig` and `HttpBackendConfig` replace the skeleton's `AgentConfig` and `HttpAgentConfig`. `OpenAIResponsesConfig` replaces `OpenAIResponsesAgent`. `AgentEntry` is new.
  - The resolved value is flat: a `BackendConfig` also has `title`, `namespace` and `backend`, which only resolution sets. Its `name` is the agent's.
  - `AgentEntry` allows extra keys. The root validator checks them against the kind's `agent_fields`.
    *Amended in Task 2:* kubed-mcp 0.10 refuses a config model whose `extra` isn't `"forbid"` (`_config.py:510`), which is CFG-1's own rule. So `AgentEntry` forbids extras, a before-validator gathers every undeclared key into a `settings` field hidden from the schema, and `resolve` reads `entry.settings`. The config an operator writes is unchanged.
  - A backends entry refuses `title`, `namespace` and `backend` (CFG-1): they are hidden from the schema, and only `resolve` sets them, validating with `context={"resolving": True}`.
  - `url_fields` (a `ClassVar`) lists the fields that may hold placeholders.
  - `BackendRegistry.line(name, namespace="default")`.
- **This PR edits the spec pages (Dr K, 2026-12-04).** Task 6 applies the amendments below. It drops *(proposed)* from the rows this plan builds in full, and marks the wiki plan `2026-12-03-config-and-cli` as replaced. The edits don't go live early:
  - the job commits `wiki/` to the wiki's `issue-3` branch and moves the pointer;
  - `wiki.yml` pushes the wiki's `master` only on a push to `main`;
  - so the edits reach `master` when the family PR merges, together with the code.
- **The names in "What it settles" are approved by Dr K (2026-12-04).**

### Spec amendments (Task 6 applies them)

- **CFG-4:**
  - The built-ins are `server`, `transport`, `telemetry`, `delivery`, `logging`, `store` and `redis`.
  - `store.url` is now `store.engine` (`memory` | `redis`) plus the `redis` section (#4's).
- **CFG-5:** 0.10 has no `tasks` section, so there is no `HotlineTasks`. It is `TasksComponent(concurrency=20)` (#6).
- **CFG-11:** the schema is `generated/config.schema.json`, beside `generated/openapi.yaml`, and `python -m kubed.mcp.generate` writes and checks both.
- **CFG-12:** the whole load message is printed, and only its first line is prefixed `hotline: `.
- **The CLI section of `config.md`:** drop "Until that ships, `upstream/cli.py` stands in…". "`serving.log_level` → `logging.level`" is history.
- **PKG-10** is overtaken: the image sets `TRANSPORT=http`, `HOST` and `PORT`.

### Not in this plan

- CFG-5 and the `store`/`redis` wiring: #4 and #6.
- The `members` section (CFG-13) and `a2a.push_hosts` (CFG-14): a later epic. A `members:` key fails the load like any unknown key.
- `scripts/generate_wiki.py` versus `python -m kubed.mcp.docs`: #8.
- The `a2a` backend's `card_url` (BCK-24): that backend lists it in its own `url_fields`.

## Global Constraints

- Install with `pip install -e ".[test,build]"` before running anything. The backends are entry points, which exist only in an installed distribution.
- Every task passes the checks CI runs. These are `Lint / Ruff` (`ruff check .` and `ruff format --check .`) and `Test` (`pytest`), plus AGENTS.md's `python scripts/generate_wiki.py --check`. From Task 5 on, `python -m kubed.mcp.generate kubed.hotline.main:create_app --check` joins them.
- Python 3.11 floor: no 3.12+ syntax. Every module starts with `from __future__ import annotations`. 88 columns.
- No new module or subpackage under `kubed/`. `kubed.hotline.upstream` stays in `[tool.setuptools].packages`.
- Import every kubed-mcp or FastMCP name from `kubed.mcp`. `config.py`, `components.py`'s top and `backends/` import no FastMCP (`test_schema_loads_no_fastmcp`).
- A check is a validator on the model that owns the field. It raises `ValueError`, and its message never quotes the value. A message may name an agent, a backend, a namespace, a `params` key or a placeholder: those are slugs the operator wrote.
- A test never calls `cli` with a config that loads, unless the command is `check` or `schema`. `serve` would run the server. Load with `create_app({...})`, or with `load_config(...)` as `Cli` calls it.
- Filling a blank deletes its `# TODO(kubed-io/hotline#3): …` comment. When the plan is done, `grep -rn "hotline#3" kubed/` prints nothing.
- kubed-mcp's output formats are read off v0.10.0. Where a test pins one (the help lines, an error's `(<source>)` label, the schema's property set), run it first. If the real text differs only in form, match the real text and say so in the PR. Never loosen an assertion to a bare substring.
- Public repo: `example.com` hosts only.
- `CHANGELOG.md`: `[Unreleased]` only. Headings `Added` / `Changed` / `Fixed` / `Removed`, each at most once, in that order.

## Review Focus

1. **An operator's 0.8-era `serving:` block** (`serving: {port: 8000}` in a mounted `config.yaml`): the load fails naming `serving` as an unknown key, exit 2, no traceback. The operator doesn't get a server on the wrong transport. Task 1: `test_an_unknown_key_fails_the_load[serving]`.
2. **A duplicate probe route.** A component left serving `/health` (the deleted stand-in, or a sibling's route) makes the health built-in refuse to start. The probes must answer 200 inside the lifespan. Task 1: `test_the_probes_answer_once_started`.
3. **An agent in namespace `ops` with `default_agent: assistant`.** A bare name means `default/assistant`, so the load fails. `default_agent: ops/assistant` loads. Task 3: `test_default_agent_is_an_address`.
4. **`generated/` left stale** by a later change to the config or a route: `pytest` fails with a hint to run `--write`. Task 5: `test_generated_is_current`.
5. **An operator's first `hotline check --config-file examples/config.yaml`**, with the referenced tokens set: it exits 0. Task 5: `test_hotline_check_loads_the_example`.

---

### Task 1: Port to kubed-mcp 0.10: `Cli`, the health built-in, `mcp.resolve`; no `serving`

**Files:**
- Modify: `kubed/hotline/main.py` (imports, `components()`, `create_app`, `cli`, docstring)
- Modify: `kubed/hotline/config.py` (delete `HotlineServing`, `SECTIONS`, and the `ServingSettings` and `Literal` imports; module docstring)
- Modify: `kubed/hotline/components.py` (`BackendsComponent.register`)
- Modify: `kubed/hotline/a2a/routes.py:13,54`, `kubed/hotline/http/routes.py:15,27` (`resolve(mcp, T)` → `await mcp.resolve(T)`)
- Modify: `kubed/hotline/upstream/routes.py` (delete `resolve`; the `TypeVar` `T` goes with it if nothing else uses it), `kubed/hotline/upstream/__init__.py` (drop the `cli.Cli`, `health.Health` and `routes.resolve` bullets)
- Delete: `kubed/hotline/upstream/cli.py`, `kubed/hotline/upstream/health.py`
- Modify: `tests/test_main.py`, `tests/test_skeleton.py`, `tests/test_backends.py`, `tests/test_packaging.py`
- Modify: `CHANGELOG.md` (`[Unreleased]` tidy), `AGENTS.md` (`config.py`'s Layout row)

**Interfaces:**
- Consumes (kubed-mcp 0.10):
  - `Cli(prog, *, build, sections=(), components=(), hooks=None, commands=None, distribution=None)`, called as `cli(argv, environ) -> int`;
  - `load_config(*, components, config=None, argv=None, environ=None) -> LoadedConfig`;
  - `await QuickMCP.resolve(T) -> T`.
- Produces:
  - `kubed.hotline.main.components() -> tuple[Component, ...]`: the five own components, new instances each call;
  - `build(loaded: LoadedConfig) -> QuickMCP` (unchanged);
  - `create_app(config: Mapping[str, Any] | None = None) -> QuickMCP`;
  - `cli = Cli(SERVER_NAME, build=build, components=components())`.
  - `kubed.hotline.config` exports `HubSettings`, `A2ASettings`, `HotlineConfig`, and no `SECTIONS`.

- [ ] **Step 1: Run the suite to see where the branch stands**

Run: `pip install -e ".[test,build]" && pytest`
Expected: FAIL. At least `test_the_image_sets_no_serving_env` and `test_the_defaults_serve_http_on_every_address` fail. They contradict the 0.10 merge. Note any other failure: Step 5 must leave none.

- [ ] **Step 2: Write the tests**

`tests/test_main.py`: import `package_version` from `kubed.hotline.names`, and `httpx2`. Replace the first five tests with these and keep `test_schema_loads_no_fastmcp`:

```python
def test_schema_prints_the_composed_config(capsys) -> None:
    assert cli(["schema"], {}) == 0
    schema = json.loads(capsys.readouterr().out)
    assert {
        "agents", "transport", "server", "hub", "a2a",
        "telemetry", "delivery", "logging", "store", "redis",
    } <= set(schema["properties"])
    assert "serving" not in schema["properties"]
    assert "OpenAIResponsesAgent" in schema["$defs"], "each kind's own fields"


def test_help_lists_every_item_with_its_flag_and_env(capsys) -> None:
    assert cli(["--help"], {}) == 0
    out = capsys.readouterr().out
    assert out.startswith("usage: hotline [<command>]")
    lines = out.splitlines()
    for flag, env in (("--agents", "HOTLINE_AGENTS"), ("--hub-max-wait", "HUB_MAX_WAIT")):
        assert any(flag in line and env in line for line in lines), flag


def test_version_is_the_distributions(capsys) -> None:
    assert cli(["--version"], {}) == 0
    assert capsys.readouterr().out == f"hotline {package_version()}\n"


def test_a_config_that_does_not_load_exits_2_with_no_traceback(capsys) -> None:
    """CFG-12: the whole message, its first line prefixed once (kubed-mcp CLI-7)."""
    assert cli(["--hub-task-ttl", "0", "--nope", "1"], {}) == 2
    err = capsys.readouterr().err
    first, *rest = err.splitlines()
    assert first.startswith("hotline: ")
    assert rest and all(line.startswith("  ") for line in rest)
    assert any("hub.task_ttl" in line for line in rest)
    assert "Traceback" not in err


def test_a_plain_hotline_serves_stdio() -> None:
    assert create_app().config.transport == "stdio"


@pytest.mark.parametrize("config", [{"nope": 1}, {"serving": {"port": 8000}}])
def test_an_unknown_key_fails_the_load(config: dict) -> None:
    with pytest.raises(ValueError, match=next(iter(config))):
        create_app(config)


async def test_the_probes_answer_once_started() -> None:
    """kubed-mcp's health built-in owns them; a second /health fails the boot."""
    asgi = create_app().server.http_app()
    async with asgi.router.lifespan_context(asgi):
        transport = httpx2.ASGITransport(app=asgi)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
            for path in ("/started", "/health", "/ready"):
                assert (await c.get(path)).status_code == 200, path
```

If 0.10's `ConfigError` doesn't subclass `ValueError`, use `pytest.raises(ConfigError, …)` with `ConfigError` from `kubed.mcp`, here and in every later task. Don't catch `Exception`.

`tests/test_skeleton.py`:
- Import `declared` alone from `kubed.hotline.upstream.routes`.
- In `test_everything_the_container_builds_resolves`, write `await mcp.resolve(key)`.
- Remove `("GET", "/health")` from `test_every_route_is_declared_with_its_models`'s set.
- In `test_a2a_off_serves_no_a2a_route`, the set is `{"/agents"}`.
- `test_health_reports_what_each_component_reports` becomes:

```python
async def test_health_reports_what_each_component_reports(http) -> None:
    body = (await http.get("/health")).json()
    assert (body["status"], body["name"], body["version"]) == (
        "ok", "hotline", package_version(),
    )
    assert body["components"]["agents"] == {
        "assistant": {"kind": "openai_responses", "status": "online"},
        "reviewer": {"kind": "openai_responses", "status": "offline"},
    }
    assert body["components"]["a2a"] == {"enabled": True}
    assert "store" in body["components"], "kubed-mcp's own report"
```

`tests/test_backends.py`: drop the `upstream.routes` import. Write `lambda cls: mcp.resolve(cls)` where it built with `resolve(mcp, cls)`, and `await mcp.resolve(BackendRegistry)` in the two tests that resolved the registry.

`tests/test_packaging.py`: replace `test_the_image_sets_no_serving_env` with:

```python
def test_the_image_serves_http_on_every_address() -> None:
    """A plain hotline serves stdio (kubed-mcp 0.10); the container serves http."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    for setting in ("TRANSPORT=http", "HOST=0.0.0.0", "PORT=8000"):
        assert re.search(rf"\b{re.escape(setting)}\b", text), setting
```

- [ ] **Step 3: Run them to verify they fail**

Run: `pytest tests/test_main.py tests/test_skeleton.py tests/test_backends.py tests/test_packaging.py -v`
Expected: FAIL.
- The old `Health` still declares `/health` through `route`, so `test_every_route_is_declared_with_its_models` and `test_a2a_off_serves_no_a2a_route` fail. `test_health_reports_…` fails on `components["store"]`.
- `test_a_plain_hotline_serves_stdio` and `test_an_unknown_key_fails_the_load[serving]` fail: `HotlineServing` still loads.
- `test_help_…` fails on `usage:`.
- `test_the_probes_answer_once_started` fails on the duplicate `/health`.
- `test_the_image_serves_http_on_every_address` and `test_everything_the_container_builds_resolves` pass: #13 already changed the Dockerfile, and 0.10 ships `mcp.resolve`.

- [ ] **Step 4: Port the code**

- `main.py`:
  - Import `from kubed.mcp import Cli, Component, LoadedConfig, load_config`. Drop the `.config` and `.upstream` imports.
  - `components()` returns the five own components and nothing else.
  - `create_app` calls `load_config(components=components(), config=config or {})`.
  - `cli = Cli(SERVER_NAME, build=build, components=components())`. Add `distribution="kubed-hotline"` only if `test_version_is_the_distributions` fails without it.
  - The module docstring drops "(`upstream.cli` until its `Cli` ships)", and says the probes are kubed-mcp's health built-in.
- `config.py`:
  - Delete `HotlineServing`, `SECTIONS` and the comment above it.
  - Import only `config` and `Field as Item` from `kubed.mcp`, and drop `Literal`.
  - The docstring says the composed config also holds kubed-mcp's own `server`, `transport`, `telemetry`, `delivery`, `logging`, `store` and `redis`.
- `components.py`, `BackendsComponent.register`:
  - Drop the `upstream.routes` import.
  - Build `BackendRegistry(agents, kinds, lambda cls: mcp.resolve(cls))`. `Build` (`backends/registry.py:13`) is `Callable[[type[Backend]], Awaitable[Backend]]`, and `mcp.resolve` returns an awaitable.
- `a2a/routes.py` and `http/routes.py`: write `await mcp.resolve(A2A)` and `await mcp.resolve(Hub)`, and drop `resolve` from their `upstream.routes` imports.
- Delete `upstream/cli.py`, `upstream/health.py`, and `resolve` from `upstream/routes.py`. In `upstream/__init__.py`, drop the three bullets that named them.
- `AGENTS.md`, the `config.py` Layout row: "The config sections (`hub`, `a2a`, and the root's `agents`)".

- [ ] **Step 5: Tidy `CHANGELOG.md` `[Unreleased]`**

There is one `### Added` and one `### Changed`.
- **Added** holds, in this order:
  - the backends-are-plugins line;
  - "`hotline check` and `hotline schema` commands; `hotline --help` lists every setting with its env var and flag, the logging, store and telemetry ones included." This line replaces the two lines that said those things.
  - the `/started` and `/ready` probes line, moved from Changed.
- **Changed** holds:
  - the `hello-world` line;
  - the `/health` line;
  - the stdio line;
  - the access-log line;
  - the `REDIS_*` line.
- Delete "The image no longer sets `TRANSPORT`, `HOST` or `PORT`…".
- Released sections are untouched.

- [ ] **Step 6: Run the checks**

Run: `ruff check . && ruff format --check . && pytest && python scripts/generate_wiki.py --check && hotline --help`
Expected: all pass. `hotline --help` exits 0 and starts `usage: hotline`. Also run `grep -rn "upstream\.\(cli\|health\)\|routes import.*resolve\|SECTIONS\|HotlineServing" kubed tests scripts`, which prints nothing.

- [ ] **Step 7: Commit**

```bash
git add -A kubed tests CHANGELOG.md AGENTS.md
git commit -m "feat: run on kubed-mcp 0.10's Cli, health built-in and mcp.resolve (#3)"
```

---

### Task 2: Backends and agents: the split, the references and the resolution (CFG-8, CFG-9, CFG-14's `namespace`, CFG-15, CFG-16, BCK-22, BCK-27)

**Files:**
- Modify: `kubed/hotline/backends/base.py`:
  - rename `AgentConfig` → `BackendConfig` and `HttpAgentConfig` → `HttpBackendConfig`;
  - add `AgentEntry`;
  - add `Backend.agent_fields`;
  - change the type of `Backend.config`.
- Modify: `kubed/hotline/backends/openai_responses.py`:
  - rename `OpenAIResponsesAgent` → `OpenAIResponsesConfig`;
  - add `conversations_url` and `url_fields`;
  - in the backend class, change `agent_fields`, the generic parameter and the annotations only. The method bodies are #5's.
- Modify: `kubed/hotline/backends/discovery.py` (the `config` check names `BackendConfig`)
- Modify: `kubed/hotline/backends/registry.py` (`resolve`; `Line.entry`; `BackendRegistry`)
- Modify: `kubed/hotline/backends/__init__.py` (exports)
- Modify: `kubed/hotline/config.py` (`BackendEntry`, `HotlineConfig.backends` and `.agents`, the root validator)
- Modify: `kubed/hotline/components.py` (`BackendsComponent.register` and `.health`)
- Modify: `tests/conftest.py`, `tests/test_backends.py`, `tests/test_main.py`
- Create: `tests/test_config.py`

**Interfaces:**
- Consumes: Task 1's `components()`, `create_app(config)`, and `load_config(*, components, argv, environ)`.
- Produces:
  - `BackendConfig(BaseModel)`, `STRICT`:
    - `name` (`SLUG`; "Unique across the backends.");
    - `kind: str`;
    - `title: str | None = None`, `namespace: str = "default"` and `backend: str | None = None`, with the description "Set when an agent resolves it.";
    - `url_fields: ClassVar[tuple[str, ...]] = ()`.

    `description`, `enabled`, `skills` and the title-default TODO move to `AgentEntry`.
  - `HttpBackendConfig(BackendConfig)`: `url`, `auth`, `timeout` as now, and `url_fields = ("url",)`.
  - `OpenAIResponsesConfig(HttpBackendConfig)`:
    - `kind: Literal["openai_responses"]`;
    - `conversations_url: str | None = None`, described as "Where a first turn makes a conversation (BCK-4): OpenAI's /v1/conversations. n8n needs none." Task 4 makes it an `AgentUrl`;
    - `url_fields = ("url", "approvals_url", "conversations_url")`.
  - `Backend.config: ClassVar[type[BackendConfig]]`, and `Backend.agent_fields: ClassVar[tuple[str, ...]] = ()`. `OpenAIResponsesBackend.agent_fields = ("model", "body")`.
  - `AgentEntry(BaseModel)`, `ConfigDict(extra="allow", hide_input_in_errors=True, json_schema_extra=_agent_properties)`:
    - `name` (`SLUG`, "Unique within its namespace.");
    - `title: str | None` (the name once validated);
    - `description: str`;
    - `enabled: bool = True`;
    - `namespace` (`SLUG`, `"default"`, "(MAIL-1)");
    - `backend: str`;
    - `params: dict[str, str] = {}`;
    - `skills: list[AgentSkill] = []`.

    `_agent_properties(schema)` adds every installed kind's `agent_fields` to the schema's `properties`, taken from that kind's `config.model_json_schema()`. Import `discover` locally there, because `discovery` imports `base`.
  - `kubed.hotline.backends.resolve(entry: AgentEntry, backend: BackendConfig, kinds: Mapping[str, type[Backend]] | None = None) -> BackendConfig` (BCK-27). See Step 4.
  - `Line(agent: BackendConfig, entry: AgentEntry, backend: Backend)`. Its methods are unchanged.
  - `BackendRegistry(backends: Sequence[BackendConfig], agents: Sequence[AgentEntry], kinds: Mapping[str, type[Backend]], build: Build)`:
    - it resolves every agent in `__init__`, keyed by `(namespace, name)`;
    - `.agents -> tuple[AgentEntry, ...]`, in config order;
    - `.kind(name, namespace="default") -> type[Backend]` raises `KeyError`;
    - `async .line(name, namespace="default") -> Line` raises `KeyError`.
  - `HotlineConfig`:
    - `backends: list[BackendEntry]` (`HOTLINE_BACKENDS`, `--backends`);
    - `agents: list[AgentEntry]` (`HOTLINE_AGENTS`, `--agents`).

    `BackendEntry` is the skeleton's `_agent_entry()` renamed `_backend_entry()`: one kind's `config`, or a `kind`-discriminated union.
  - `tests/test_config.py` exports `BACKEND`, `N8N`, `AGENT`, `n8n(name, agent_id, **more)`, `load(argv=(), environ=None)` and `agents(*entries, backends=(BACKEND,), **sections)`. Tasks 3 to 5 use them.

- [ ] **Step 1: Write the tests**

`tests/conftest.py`: the server under test has one backend, and both agents reach it by `{name}`:

```python
BACKENDS: list[dict[str, Any]] = [
    {
        "name": "main",
        "kind": "openai_responses",
        "url": "http://agents.example.com/{name}/responses",
    }
]
AGENTS: list[dict[str, Any]] = [
    {"name": "assistant", "description": "A general assistant.", "backend": "main"},
    {
        "name": "reviewer",
        "description": "Reviews pull requests.",
        "backend": "main",
        "enabled": False,
    },
]
```

The `mcp` fixture builds `create_app({"backends": BACKENDS, "agents": AGENTS})`.

`tests/test_backends.py`:
- Rename the imports. `EchoAgent` becomes `EchoConfig(HttpBackendConfig)` with `kind: Literal["echo"]` and `shout: bool = False`.
- `test_an_entry_of_the_config_is_typed_by_its_kind` reads `mcp.config.backends[0]`.
- `test_discovery_refuses_a_config_that_does_not_narrow_kind` uses `config = BackendConfig`.
- The container test builds `BackendRegistry([EchoConfig(name="echo", kind="echo", url="http://x.example.com", shout=True)], [AgentEntry(name="echo", description="d", backend="echo")], {"echo": EchoBackend}, lambda cls: mcp.resolve(cls))`.
- `test_a_configured_agent_reaches_its_backend` adds `assert line.agent.url == "http://agents.example.com/assistant/responses"`.

`tests/test_main.py`: the schema test also requires `"backends"` among the properties, and `"OpenAIResponsesConfig" in schema["$defs"]`.

`tests/test_config.py`:

```python
"""The config: what each section accepts, and what fails the load."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

import anyio
import pytest
from kubed.mcp import load_config

from kubed.hotline.backends import BackendRegistry, discover, resolve
from kubed.hotline.backends.openai_responses import OpenAIResponsesConfig
from kubed.hotline.main import components, create_app

pytestmark = pytest.mark.unit

BACKEND: dict[str, Any] = {
    "name": "main",
    "kind": "openai_responses",
    "url": "https://agents.example.com/agent-webhook/assistant/responses",
}

# One n8n connection, serving every n8n Agent by its id (CFG-15).
N8N: dict[str, Any] = {
    "name": "n8n",
    "kind": "openai_responses",
    "url": "https://agents.example.com/agent-webhook/{agent_id}/responses",
    "approvals_url": "https://agents.example.com/agent-webhook/{agent_id}/approvals",
    "continuity": "conversation",
}

AGENT: dict[str, Any] = {
    "name": "assistant",
    "description": "General help.",
    "backend": "main",
}


def load(argv: Sequence[str] = (), environ: Mapping[str, str] | None = None):
    """The config as ``hotline`` loads it, without serving: the call ``Cli`` makes."""
    return load_config(
        components=components(), argv=list(argv), environ=environ or {}
    ).config


def agents(
    *entries: dict[str, Any],
    backends: Sequence[dict[str, Any]] = (BACKEND,),
    **sections: Any,
):
    """The config of a server given ``backends`` and ``entries`` in code."""
    config = {"backends": list(backends), "agents": list(entries), **sections}
    return create_app(config).config


def n8n(name: str, agent_id: str, **more: Any) -> dict[str, Any]:
    return {
        "name": name,
        "description": f"The {name} agent.",
        "backend": "n8n",
        "params": {"agent_id": agent_id},
        **more,
    }
```

The tests, each with exactly these assertions:

| Test | Asserts |
|---|---|
| `test_there_are_no_backends_or_agents_by_default` | `(load().backends, load().agents) == ([], [])` |
| `test_backends_and_agents_load_from_env_as_json` | with `HOTLINE_BACKENDS=json.dumps([BACKEND])` and `HOTLINE_AGENTS=json.dumps([AGENT])`, the names are `["main"]` and `["assistant"]` |
| `test_a_backend_takes_its_kinds_model_and_defaults` | `type(backend) is OpenAIResponsesConfig`. `(continuity, approvals_url, conversations_url) == ("previous_response_id", None, None)`. `(model, body, stream) == (None, {}, False)`. `(auth.type, auth.header) == ("none", "Authorization")`. `timeout == 300` |
| `test_a_bad_backend_field_fails_naming_it` | parametrized: `{"modle": "gpt-5"}` → `backends\[0\]\.modle`, `{"kind": "nonesuch"}` → `backends\[0\]`, `{"timeout": 0}` → `backends\[0\]\.timeout`, `{"continuity": "session"}` → `backends\[0\]\.continuity`, `{"name": "Main"}` → `backends\[0\]\.name`; each `pytest.raises(ValueError, match=where)` |
| `test_an_agent_takes_the_spec_defaults` | `(title, enabled, skills) == ("assistant", True, [])` and `(namespace, params) == ("default", {})` |
| `test_a_title_given_is_kept` | `title == "Assistant"` |
| `test_a_name_off_the_slug_rule_fails` | parametrized over `"Assistant", "-a", "a-", "a_b", "x" * 65, ""`; `match=r"agents\[0\]\.name"` |
| `test_an_agent_must_name_a_configured_backend` | `backend: nobody` → `agent assistant names backend nobody, which is not configured`; no `backend` → `agents\[0\]\.backend` |
| `test_two_backends_with_one_name_fail_naming_it` | `two backends are named main` |
| `test_two_agents_with_one_name_fail_naming_it` | `two agents are named assistant in namespace default` |
| `test_one_name_in_two_namespaces_is_two_agents` | `[("default", "assistant"), ("ops", "assistant")]` |
| `test_an_agent_sets_only_what_its_kind_allows` | `model: gpt-5` + `body` resolves to `model == "gpt-5"`; `timeout: 5` → `agent assistant: timeout is not a per-agent setting of openai_responses` |
| `test_the_agents_setting_wins_over_the_backends` | backend `model gpt-4.1, body {"top_p": 1}`. The plain agent resolves to those. The other agent's `gpt-5, {"tools": []}` wins. `config.backends[0].model == "gpt-4.1"` afterwards |
| `test_one_backend_serves_many_agents_by_params` | `n8n("assistant","abc123")`, `n8n("ops","def456")` on `[N8N]`. The first `url` ends `/abc123/responses`. The second `approvals_url` ends `/def456/approvals`. `type(first) is OpenAIResponsesConfig`. `(name, title, backend) == ("assistant", "assistant", "n8n")`. `continuity == "conversation"`. The entry's `url` still ends `/{agent_id}/responses` |
| `test_name_and_namespace_fill_placeholders_after_params` | `https://agents.example.com/{namespace}/{name}/r` with `namespace: ops` → `…/ops/assistant/r`; `params: {name: other}` → ends `/other/r` |
| `test_a_placeholder_with_no_value_fails_naming_the_agent_and_key` | `params: {}` on `N8N` → `agent assistant: placeholder \{agent_id\}` |
| `test_a_params_key_no_placeholder_uses_fails_naming_it` | `params: {team: ops}` → `agent assistant: params key team is used by` |
| `test_the_filled_url_is_checked_and_never_echoed` | `https://{host}/responses` with `host: bot:hunter2@agents.example.com` → `agent assistant: url must not embed`, and `"hunter2"` not in the message. **Task 4 makes this pass**: mark it `@pytest.mark.xfail(strict=True, reason="CFG-3: Task 4")`, and Task 4 removes the mark |
| `test_the_registry_hands_each_call_the_resolved_config` | `BackendRegistry(config.backends, config.agents, discover(), build)` with an `async def build(cls): return cls(None)`. `.agents` names `["assistant", "ops"]`. `.kind("ops") is discover()["openai_responses"]`. In `anyio.run`: `line("ops").agent.url` ends `/def456/responses`, `line.entry.name == "ops"`, and `line("ops", "elsewhere")` raises `KeyError` |
| `test_every_backend_model_forbids_unknown_keys_and_hides_input` | for `BackendConfig, HttpBackendConfig, AgentAuth, EnvRef, OpenAIResponsesConfig`: `extra == "forbid"` and `hide_input_in_errors is True`. `AgentEntry`: `extra == "allow"` and `hide_input_in_errors is True` |

- [ ] **Step 2: Run to verify they fail**

Run: `pytest tests/test_config.py -v`
Expected: FAIL at import: `ImportError: cannot import name 'resolve'`.

- [ ] **Step 3: Split the models (`base.py`, `openai_responses.py`, `discovery.py`)**

Make the shapes in Interfaces.
- The `TypeVar` `A` is bound to `BackendConfig`.
- The docstrings say a backend config model is a connection, one entry of `backends`. A backend subclasses it, narrows `kind` to its own `Literal`, and adds fields.
- `AgentEntry` goes after `HttpBackendConfig`. Its `model_validator(mode="after")` `_title_defaults_to_name` sets `title = name` only when `title` is `None`.
- Leave `AgentAuth`'s and `HttpBackendConfig`'s CFG-2 and CFG-3 TODOs for Task 4.
- In `discovery._checked`: `issubclass(model, BackendConfig)`, and the message `config must subclass BackendConfig`.

- [ ] **Step 4: `resolve` and the registry (`registry.py`)**

Implement `resolve(entry, backend, kinds=None) -> BackendConfig` in this order. Every failure is `ValueError(f"agent {entry.name}: …")`, and no message quotes a value.
1. `kind = (kinds or discover())[backend.kind]`.
2. Every key of `entry.model_extra` must be in `kind.agent_fields`. If not, fail with `agent <name>: <key> is not a per-agent setting of <kind>`.
3. `values = {"name": entry.name, "namespace": entry.namespace, **entry.params}`, so `params` win over name and namespace.
4. `data = {**dict(backend), **extras, "name": entry.name, "title": entry.title, "namespace": entry.namespace, "backend": backend.name}`. `dict(backend)` keeps nested models and `SecretStr` as objects.
5. For each field in `type(backend).url_fields` whose value is a `str`, replace each `\{(\w+)\}` from `values`, and record each key used. A key with no value fails: `agent <name>: placeholder {<key>} has no value`.
6. A `params` key never used fails: `agent <name>: params key <key> is used by no placeholder`.
7. `return type(backend).model_validate(data)`. A `ValidationError` becomes `ValueError(f"agent {name}: " + "; ".join(f"{'.'.join(map(str, e['loc']))} {e['msg']}" for e in exc.errors()))`, raised `from None`.

Put the placeholder pattern in `base.py` as `_PLACEHOLDER = re.compile(r"\{(\w+)\}")`, because Task 4's URL check reuses it.

`BackendRegistry.__init__` maps backends by name and resolves every agent with the `kinds` it was given. `line` builds `Line(resolved, entry, await build(kinds[resolved.kind]))`. Export `AgentEntry`, `BackendConfig`, `HttpBackendConfig` and `resolve` from `backends/__init__.py`, and drop the old names.

- [ ] **Step 5: The root section and the component**

In `config.py`, `HotlineConfig` gets:
- the docstring "The root section: the connections and the agents this hub fronts.";
- `backends` before `agents`, with these docs:
  - `backends`: "The named connections, as a YAML list or a JSON array. An entry's kind names an installed backend, which adds its own fields."
  - `agents`: "The configured agents, as a YAML list or a JSON array. Each names a backend, and its params fill that backend's {key} placeholders."
- in place of the CFG-9 TODO, `@model_validator(mode="after") _entries_hold_together`, which runs this sequence:
  1. A repeated backend name fails: `two backends are named <name>`.
  2. A repeated `(namespace, name)` fails: `two agents are named <name> in namespace <ns>`.
  3. An unknown `backend` fails: `agent <name> names backend <b>, which is not configured`.
  4. Then it calls `resolve(agent, backend)` for each agent.

Leave the CFG-7 TODO for Task 3.

In `components.py`, `BackendsComponent.register` passes `BackendRegistry(backends, agents, kinds, lambda cls: mcp.resolve(cls))`, with both lists read off the section. `health` maps each agent to `{"kind": <its backend's kind>, "status": "online" | "offline"}`, with the kind looked up by `agent.backend` among `section.backends`.

- [ ] **Step 6: Run the checks**

Run: `ruff check . && ruff format --check . && pytest && python scripts/generate_wiki.py --check`
Expected: PASS. `test_the_filled_url_is_checked_and_never_echoed` reports XFAIL. `test_health_reports_what_each_component_reports` passes unchanged against the new conftest.

- [ ] **Step 7: Commit**

```bash
git add kubed/hotline/backends kubed/hotline/config.py kubed/hotline/components.py tests
git commit -m "feat: backends are named connections and agents choose one, resolved at load (CFG-15, CFG-16, BCK-27)"
```

---

### Task 3: The sections' checks (CFG-1, CFG-6, CFG-7)

**Files:**
- Modify: `kubed/hotline/config.py` (`HubSettings`, `A2ASettings.default_agent`'s doc, `HotlineConfig`)
- Modify: `tests/test_config.py`

**Interfaces:**
- Consumes: Task 2's `BACKEND`, `AGENT`, `load` and `agents`.
- Produces:
  - `HubSettings` refuses `max_wait < default_wait` with `max_wait must be at least default_wait`.
  - `HotlineConfig` refuses an `a2a.default_agent` address that no agent has, with `a2a.default_agent names no configured agent`. It runs on the composed config, where `a2a` is a field. A bare `HotlineConfig` has none.
  - `kubed.hotline.config.address(value: str) -> tuple[str, str]`: `(namespace, name)`, split on the last `/`, where a bare name means `default` (MAIL-2). #7's `A2A.default_agent` reuses it.

- [ ] **Step 1: Write the tests**

Add `from kubed.hotline.config import A2ASettings, HotlineConfig, HubSettings, address` and this table:

```python
ITEMS = [
    ("HUB_TASK_TTL", "--hub-task-ttl", "hub", "task_ttl", "60", 60),
    ("HUB_CONTEXT_TTL", "--hub-context-ttl", "hub", "context_ttl", "120", 120),
    ("HUB_POLL_INTERVAL", "--hub-poll-interval", "hub", "poll_interval", "0.5", 0.5),
    ("HUB_DEFAULT_WAIT", "--hub-default-wait", "hub", "default_wait", "0", 0.0),
    ("HUB_MAX_WAIT", "--hub-max-wait", "hub", "max_wait", "45", 45.0),
    ("A2A_ENABLED", "--a2a-enabled", "a2a", "enabled", "false", False),
    ("A2A_PUBLIC_URL", "--a2a-public-url", "a2a", "public_url",
     "https://hotline.example.com", "https://hotline.example.com"),
]
```

`A2A_DEFAULT_AGENT` has no row: it can't load without an agent, so `test_default_agent_is_an_address` covers it.

| Test | Asserts |
|---|---|
| `test_the_hub_and_a2a_defaults_are_the_specs` | `load().hub.model_dump() == {"task_ttl": 86400, "context_ttl": 604800, "poll_interval": 1.0, "default_wait": 30.0, "max_wait": 90.0}`, and `a2a.model_dump() == {"enabled": True, "public_url": None, "default_agent": None}` |
| `test_each_item_reads_its_env_var_and_its_flag` | parametrized over `ITEMS`: `load(environ={env: raw})` and `load([arg, raw])` each give `value` |
| `test_a_flag_beats_env_beats_the_file` | a `config.yaml` with `hub: {max_wait: 50}` via `CONFIG_FILE` gives 50. Adding `HUB_MAX_WAIT=60` gives 60. Adding `--hub-max-wait 70` gives 70 (check `hotline --help` for the file item's env and flag names) |
| `test_every_section_forbids_unknown_keys_and_hides_input` | for `HotlineConfig, HubSettings, A2ASettings`: `extra == "forbid"` and `hide_input_in_errors is True` |
| `test_an_unknown_key_fails_naming_it_and_no_value_is_echoed` | a file with `hub: {task_tll: 5, poll_interval: s3cr3t-value}` → `match="task_tll"`. `"hub.poll_interval"` is in the message and `"s3cr3t-value"` is not |
| `test_an_out_of_range_hub_value_fails_naming_its_item` | parametrized over `HUB_TASK_TTL=0`, `HUB_CONTEXT_TTL=-1`, `HUB_POLL_INTERVAL=0`, `HUB_DEFAULT_WAIT=-0.5`. The message names `hub.<field>` and the variable. Match 0.10's real `(<source>)` label, as Global Constraints says: run one first |
| `test_max_wait_below_default_wait_fails` | parametrized `{"default_wait": 100}`, `{"max_wait": 10}`, `{"default_wait": 5, "max_wait": 4}` → `create_app({"hub": hub})` raises `max_wait must be at least default_wait` |
| `test_max_wait_may_equal_default_wait` | 45 and 45 load |
| `test_an_address_is_namespace_and_name` | `address("assistant") == ("default", "assistant")` and `address("ops/assistant") == ("ops", "assistant")` |
| `test_default_agent_is_an_address` | `agents(AGENT, a2a={"default_agent": "nobody"})` raises `a2a\.default_agent names no configured agent`. So does `load(environ={"A2A_DEFAULT_AGENT": "assistant"})` with no agents. `agents(AGENT, a2a={"default_agent": "assistant"})` and `"default/assistant"` load. With `{**AGENT, "namespace": "ops"}`, `"ops/assistant"` loads and a bare `"assistant"` fails (Review Focus 3) |

- [ ] **Step 2: Run to verify which fail**

Run: `pytest tests/test_config.py -v`
Expected: FAIL.
- `test_an_address_is_namespace_and_name` fails at import (`address`), so the whole module fails at collection.
- Once `address` exists, the three `test_max_wait_below_default_wait_fails` cases and `test_default_agent_is_an_address` fail with `DID NOT RAISE`.
- The rest pass: they pin what the sections already do.

- [ ] **Step 3: Fill the two blanks in `config.py`**

- `address(value)` as in Interfaces.
- `HubSettings`: a `model_validator(mode="after")` `_max_wait_covers_default_wait` replaces the CFG-6 TODO.
- `HotlineConfig`: a `model_validator(mode="after")` `_default_agent_is_configured` replaces the CFG-7 TODO. It reads `getattr(getattr(self, "a2a", None), "default_agent", None)`, and fails when it isn't `None` and `address(wanted)` isn't among the agents' `(namespace, name)`.
- `A2ASettings.default_agent`'s doc: "The agent /a2a and the root card serve, as namespace/name (a bare name is in default); the sole agent when unset."

- [ ] **Step 4: Run the checks**

Run: `ruff check . && ruff format --check . && pytest && python scripts/generate_wiki.py --check`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add kubed/hotline/config.py tests/test_config.py
git commit -m "feat: the config refuses max_wait below default_wait and a default_agent address no agent has (CFG-6, CFG-7)"
```

---

### Task 4: A connection's checks (CFG-2, CFG-3)

**Files:**
- Modify: `kubed/hotline/backends/base.py` (`AgentAuth`, `HttpBackendConfig.url`; new `AgentUrl`)
- Modify: `kubed/hotline/backends/__init__.py` (export `AgentUrl`)
- Modify: `kubed/hotline/backends/openai_responses.py` (the types of `approvals_url` and `conversations_url`, and the import; nothing else)
- Modify: `tests/test_config.py`

**Interfaces:**
- Consumes: Task 2's `BACKEND`, `AGENT`, `load`, `agents`, `resolve` and `_PLACEHOLDER`.
- Produces:
  - `kubed.hotline.backends.AgentUrl = Annotated[str, AfterValidator(_http_url)]`. It accepts an `http` or `https` URL with a host and no userinfo. It is checked with each `{key}` placeholder read as `x`, and checked again filled when an agent resolves.
    - Messages, in this order: `must not embed a credential: put it in auth`, then `must be an http or https URL`.
  - `HttpBackendConfig.url: AgentUrl`. `OpenAIResponsesConfig.approvals_url` and `.conversations_url` are `AgentUrl | None`.
  - `AgentAuth.token` is a `SecretStr` or `None` once validated. A `field_validator("token")` replaces an `EnvRef` with `SecretStr(os.environ[NAME])`, and returns a `SecretStr` unchanged. Messages:
    - `environment variable <NAME> is not set`;
    - `environment variable <NAME> is empty` (also when blank);
    - a `model_validator(mode="after")`: `auth type <type> needs a token`, when `type != "none"` and the token is missing or empty.

- [ ] **Step 1: Write the failing tests**

Add `from pydantic import SecretStr`, and:

```python
BEARER_REF = {"type": "bearer", "token": {"env": "ASSISTANT_TOKEN"}}
URL_FIELDS = ["url", "approvals_url", "conversations_url"]
CONVERSATIONS = "https://openai.example.com/v1/conversations"


def with_auth(auth: dict[str, Any]) -> dict[str, Any]:
    return {**BACKEND, "auth": auth}
```

| Test | Asserts |
|---|---|
| `test_an_env_reference_resolves_and_never_shows` | with `ASSISTANT_TOKEN=tok-123` set, the backend's `auth.token` is a `SecretStr` with value `tok-123`, and `"tok-123"` is in neither `repr(config)` nor `config.model_dump_json()` |
| `test_an_env_reference_in_hotline_backends_resolves` | the same reference given in `HOTLINE_BACKENDS` through `load(environ=…)` resolves to `tok-123` |
| `test_a_resolved_agent_keeps_the_secret` | `resolve(...)` of the agent has `auth.token.get_secret_value() == "tok-123"`: a second validation keeps the secret, not its mask |
| `test_a_literal_token_is_a_secret` | `{"type": "header", "header": "X-Api-Key", "token": "tok-456"}` gives a `SecretStr` with that value |
| `test_an_unset_env_reference_fails_naming_the_variable` | after `monkeypatch.delenv`: `environment variable ASSISTANT_TOKEN is not set` |
| `test_an_empty_env_reference_fails` | parametrized `""` and `"  "`: `environment variable ASSISTANT_TOKEN is empty` |
| `test_bearer_and_header_need_a_token` | parametrized `{"type": "bearer"}`, `{"type": "header"}`, `{"type": "bearer", "token": ""}`: `needs a token`, and `backends[0].auth` is in the message |
| `test_a_url_with_userinfo_fails_without_echoing_it` | parametrized over `URL_FIELDS`: `https://bot:hunter2@agents.example.com/x` → `put it in auth`, `backends[0].<field>` is in the message, and `hunter2` is not |
| `test_a_url_that_is_not_http_fails` | `URL_FIELDS` × (`agents.example.com/responses`, `ftp://agents.example.com/r`, `https:///responses`): `must be an http or https URL`, naming `backends[0].<field>` |
| `test_a_placeholder_is_fine_in_a_url_field_and_in_the_host` | an agent-less config with `https://{agent_id}.example.com/{agent_id}/r` loads, and the entry keeps the placeholder |
| `test_a_conversations_url_is_a_backend_setting_not_an_agents` | on the backend, it resolves to `CONVERSATIONS`; on an agent, `conversations_url is not a per-agent setting` |

Remove the `xfail` mark from `test_the_filled_url_is_checked_and_never_echoed`.

- [ ] **Step 2: Run to verify which fail**

Run: `pytest tests/test_config.py -v`
Expected: FAIL.
- The three env-reference resolution tests fail: the token is still an `EnvRef`.
- These fail with `DID NOT RAISE`: the unset and empty references, the need-a-token cases, the URL tests, and the filled-URL test.
- The literal-token, placeholder and conversations-url tests pass.

- [ ] **Step 3: Fill the blanks in `base.py`, and type the URL fields**

- Implement as Interfaces says. `_http_url` runs `urlsplit` on the placeholder-substituted value, checks `"@" in netloc` first, then the scheme and `hostname`, and returns the value unchanged.
- The `_resolve` validator's docstring says it reads `os.environ` because kubed-mcp hands a validator no environ.
- Delete both `# TODO(kubed-io/hotline#3)` comments.
- In `openai_responses.py`, import `AgentUrl` and change the two field types.

- [ ] **Step 4: Run the checks**

Run: `ruff check . && ruff format --check . && pytest && python scripts/generate_wiki.py --check`
Expected: PASS. `grep -rn "hotline#3" kubed/` prints nothing.

- [ ] **Step 5: Commit**

```bash
git add kubed/hotline/backends tests/test_config.py
git commit -m "feat: backend entries resolve env-referenced tokens and refuse a URL with a credential or no HTTP scheme (CFG-2, CFG-3)"
```

---

### Task 5: `generated/`, the example config, the CLI's pins, the docs (CFG-10, CFG-11, CFG-12)

**Files:**
- Create: `generated/config.schema.json` and `generated/openapi.yaml` (from the generator; never hand-edited)
- Create: `examples/config.yaml`
- Modify: `tests/test_main.py`, `tests/test_config.py`
- Modify: `.github/workflows/test.yml` (push `paths`: `generated/**`, `examples/**`)
- Modify: `CHANGELOG.md` (`[Unreleased]` → Added), `AGENTS.md` (Layout, Local verification, Learned invariants)

**Interfaces:**
- Consumes:
  - `kubed.mcp.generate.main(argv: list[str]) -> int`: 0 when current; 1 with a diff when a file is stale or the folder holds an extra file; 2 when a file can't be read.
  - `cli(argv, environ) -> int`, and Task 2's `load` and `resolve`.
- Produces: `generated/` (editors read the schema; `test_generated_is_current` holds both files) and `examples/config.yaml`.

- [ ] **Step 1: Write the tests**

`tests/test_main.py`: add `import pathlib`, `REPO = pathlib.Path(__file__).resolve().parent.parent`, and:

```python
def test_generated_is_current() -> None:
    from kubed.mcp.generate import main as generate

    out = str(REPO / "generated")
    assert generate(["kubed.hotline.main:create_app", "--check", "--out", out]) == 0, (
        "generated/ is stale: run "
        "`python -m kubed.mcp.generate kubed.hotline.main:create_app --write`"
    )


def test_serve_is_the_default_command(capsys) -> None:
    assert cli(["serve", "--port", "nine"], {}) == 2
    named = capsys.readouterr().err
    assert cli(["--port", "nine"], {}) == 2
    assert capsys.readouterr().err == named
    assert "server.port (arg --port)" in named
```

Both `cli` calls fail the load, so neither serves. Confirm the `(arg --port)` label by running it first.

`tests/test_config.py`: add `import pathlib`, `EXAMPLE = pathlib.Path(__file__).resolve().parent.parent / "examples" / "config.yaml"`, and two tests. Both set `ASSISTANT_TOKEN=a` and `OPENAI_API_KEY=b` with `monkeypatch.setenv`.

| Test | Asserts |
|---|---|
| `test_the_example_config_loads` | `load(["--config-file", str(EXAMPLE)])`. `config.transport == "http"` and `(config.server.host, config.server.port) == ("0.0.0.0", 8000)`. Backends `n8n` and `openai`. `n8n.continuity == "conversation"` and `n8n.auth.token.get_secret_value() == "a"`. `openai.conversations_url` ends `/v1/conversations`. The agents are `[("default", "assistant"), ("default", "ops"), ("default", "researcher")]`. Resolved: `assistant.approvals_url` ends `/abc123/approvals`, `ops.url` ends `/def456/responses`, and `(researcher.model, researcher.body["tools"]) == ("gpt-5", [])`. `config.a2a.public_url == "https://hotline.example.com"` |
| `test_hotline_check_loads_the_example` | `cli(["check", "--config-file", str(EXAMPLE)], {}) == 0`, with `from kubed.hotline.main import cli` (Review Focus 5) |

- [ ] **Step 2: Run to verify they fail**

Run: `pytest tests/test_main.py tests/test_config.py -k "generated or example or default_command" -v`
Expected: FAIL.
- `test_generated_is_current` fails: there is no `generated/`.
- Both example tests fail naming the missing file.
- `test_serve_is_the_default_command` passes: it pins CFG-10, which `Cli` already does.

- [ ] **Step 3: Write `examples/config.yaml`**

This is the wiki plan's example with three changes:
- the header is `# yaml-language-server: $schema=../generated/config.schema.json`;
- the `serving:` block becomes `transport: http` at the top and `server: {host: 0.0.0.0, port: 8000}`;
- the "store and tasks … arrive with its next release" line becomes `# store: {engine: memory}   # or redis, with a redis: section`.

Contents, in order:
- the header comment: how to run it (`hotline --config-file examples/config.yaml`), and the precedence: flag > env > file;
- `transport` and `server`;
- `hub`, with all five fields at their defaults, each with a one-line comment;
- `a2a`, with `enabled: true`, `public_url: https://hotline.example.com`, and a commented `# default_agent: assistant   # or namespace/name; the sole agent when unset`;
- the commented `store` line;
- `backends`:
  - `n8n`: `openai_responses`, with `url` and `approvals_url` on `https://agents.example.com/agent-webhook/{agent_id}/…`, `continuity: conversation`, and `auth: {type: bearer, token: {env: ASSISTANT_TOKEN}}`, plus a comment that n8n serves no stream, background or cancel;
  - `openai`: `url: https://openai.example.com/v1/responses`, `conversations_url: https://openai.example.com/v1/conversations`, `continuity: conversation`, and a bearer token from `OPENAI_API_KEY`;
- `agents`:
  - `assistant` (`title: Assistant`, `backend: n8n`, `params: {agent_id: abc123}`, one skill `general`);
  - `ops` (`backend: n8n`, `params: {agent_id: def456}`);
  - `researcher` (`backend: openai`, `model: gpt-5`, `body: {instructions: Answer with sources., tools: []}`).

- [ ] **Step 4: Generate `generated/`**

Run this in an environment with only `kubed-hotline` installed: no other distribution in `backends.hotline.kubed.io`. `pip list | grep -i hotline` shows one.

`python -m kubed.mcp.generate kubed.hotline.main:create_app --write`

Check that `generated/config.schema.json` has `OpenAIResponsesConfig` under `$defs`, and `model` and `body` under `AgentEntry`'s properties. Put nothing else in `generated/`: `--check` fails on an extra file. Check whether `.dockerignore` and `image.yml` need it. Neither does, because nothing at runtime reads `generated/`. Say so in the PR.

- [ ] **Step 5: CI paths, the changelog and AGENTS.md**

- `.github/workflows/test.yml`, the push `paths`: add `- generated/**` and `- examples/**` after `- scripts/**`.
- `CHANGELOG.md` `[Unreleased]`, `### Added`, appended:
  - `` - A config file, env vars and flags for `backends`, `agents`, `hub` and `a2a` (see `examples/config.yaml`): a backend is a named connection, and an agent names one and fills its `{key}` placeholders from `params`. Tokens can come from env vars. ``
  - `` - The config's JSON Schema at `generated/config.schema.json`, for editors, beside the OpenAPI document at `generated/openapi.yaml`. ``
- `AGENTS.md`:
  - Layout, two rows after `scripts/generate_wiki.py`:
    - `` | `generated/` | The config's JSON Schema and the OpenAPI document, written by `python -m kubed.mcp.generate kubed.hotline.main:create_app --write`. A test fails when they are stale | ``
    - `` | `examples/config.yaml` | An example config that loads. A test holds it | ``
  - The `config.py` row: "The config sections (`hub`, `a2a`, and the root's `backends` and `agents`)".
  - Local verification gains `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`.
  - Learned invariants, appended:
    - `` - **A config check is a validator that quotes no value.** It goes on the model that owns the field and raises `ValueError`; kubed-mcp keeps its text as written. A check that reads two sections or two entries goes on the root section, which the composed config subclasses, and stays idempotent: kubed-mcp may validate it twice. An `{env: NAME}` reference reads `os.environ`, so a test sets it with `monkeypatch.setenv`. ``
    - `` - **A backend's methods get the resolved config, never an entry.** `resolve(entry, backend)` (BCK-27) fills the placeholders and applies the agent's `agent_fields`; the root validator runs it at load, so an unresolvable agent never boots. ``
    - `` - **A test never serves.** `cli([...])` with a config that loads runs the server and never returns, unless the command is `check` or `schema`. Load with `create_app({...})`, or with `load_config(...)` as `Cli` calls it. ``
    - `` - **A change to a route or to the config regenerates `generated/` in the same PR** (`python -m kubed.mcp.generate kubed.hotline.main:create_app --write`). ``

- [ ] **Step 6: Run the full check**

Run: `ruff check . && ruff format --check . && pytest && python scripts/generate_wiki.py --check && python -m kubed.mcp.generate kubed.hotline.main:create_app --check && hotline --help`
Expected:
- All pass. The help lists `--backends` with `HOTLINE_BACKENDS` and `--agents` with `HOTLINE_AGENTS`.
- `grep -rn "hotline#3" kubed/` prints nothing.
- `ls kubed/hotline/upstream` shows `__init__.py`, `routes.py` and `state.py`.
- `git status wiki` is clean: the wiki edits are Task 6's.

- [ ] **Step 7: Commit**

```bash
git add generated examples tests .github/workflows/test.yml CHANGELOG.md AGENTS.md
git commit -m "feat: commit generated/ (config schema, OpenAPI) and examples/config.yaml (CFG-11, CFG-12)"
```

---

### Task 6: The spec pages: the amendments, the *(proposed)* marks, and the replaced plan

Prose only, in the `wiki/` submodule, so there's no test cycle. The checks are the wiki's own. Write it last, so it describes what Tasks 1–5 built.

**Files:**
- Modify: `wiki/superpowers/specs/config.md` (CFG-4, CFG-5, CFG-11, CFG-12, the CLI section's intro, and the marks)
- Modify: `wiki/superpowers/specs/package.md` (PKG-10, and the marks)
- Modify: `wiki/superpowers/specs/backends.md` (BCK-27's mark)
- Modify: `wiki/superpowers/plans/2026-12-03-config-and-cli.md` (its History header)

**Interfaces:**
- Consumes: what Tasks 1–5 built, and the names they gave it.
- Produces: spec rows that say what the code does. Siblings (#4, #6, #7, #8) read them at `issue-2`'s `wiki` pointer.

- [ ] **Step 1: Rewrite the amended rows**

Each row keeps its number and position. The new text:

- **CFG-4** keeps *(proposed)*: `members` isn't built.
  > The config is composed of `kubed-mcp`'s built-in sections (`server`, `transport`, `telemetry`, `delivery`, `logging`, `store`, `redis`) and Hotline's `hub`, `a2a`, `members`, `backends` and `agents`. Each of Hotline's sections is taken by the component that reads it (`kubed-mcp` CMP-2), which is how it joins the config. `store.engine` (`memory` | `redis`) picks the store's backend, and the `redis` section is its connection (`kubed-mcp` STO-2). Hotline restates neither.
- **CFG-5** keeps *(proposed)*: #6 builds it. The code block goes.
  > Hotline runs `kubed-mcp`'s tasks component with a concurrency of `20`: `main.components()` includes `TasksComponent(concurrency=20)`, and work takes `Inject[Docket]`. `kubed-mcp` 0.10 has no `tasks` section, so there is nothing to subclass.
- **CFG-11**, no mark:
  > `hotline schema` prints the composed config's JSON Schema. The repo commits it as `generated/config.schema.json`, beside the OpenAPI document `generated/openapi.yaml`. `python -m kubed.mcp.generate kubed.hotline.main:create_app --write` writes both, and a test runs it with `--check`, failing when either is stale. A change to a route or to the config regenerates them in the same pull request.
- **CFG-12**, no mark:
  > A config error exits with code `2` and prints the load's whole message to stderr, with no traceback and no rejected value. Only its first line is prefixed `hotline: `; the lines after it are the indented `<path> (<source>): <message>` entries (`kubed-mcp` CLI-7). The repo ships `examples/config.yaml`, which loads without error.
- **The CLI section's intro paragraph:**
  > The CLI is `kubed-mcp`'s `Cli("hotline", build=…, components=…)` (its CLI area, CLI-1 to CLI-8), with the script entry `hotline = "kubed.hotline.main:cli"`. `--version` reads the `hotline` script's distribution, and `hotline check` loads the config and prints the boot line without serving. The log level is `logging.level` (`LOG_LEVEL`, its LOG area).
- **PKG-10**, no mark:
  > The image sets `TRANSPORT=http`, `HOST=0.0.0.0` and `PORT=8000`, because a plain `hotline` serves stdio on 127.0.0.1 (`kubed-mcp` 0.10's default). Env beats a mounted `config.yaml`, so a `transport` or `server` in the file is shadowed in the container: override them with env vars or flags. `test_packaging` holds the three.

If a sentence names something Tasks 1–5 named differently, use the built name and say so in the PR. This covers a command, the flag's source label, and the generator's arguments.

- [ ] **Step 2: Move the *(proposed)* marks**

A row loses its mark when this branch builds all of it (`Specification.md`: "loses the mark when it ships").
- **Drop the mark from:**
  - PKG-6, PKG-7 and PKG-10;
  - CFG-1, CFG-2, CFG-6 to CFG-12, and CFG-16;
  - BCK-27.
- **Keep the mark on:**
  - CFG-3: `card_url` and the wake webhook's `url` arrive with the `a2a` backend and `members`;
  - CFG-4 and CFG-5;
  - CFG-13 and CFG-14;
  - CFG-15: the `a2a` backend's table;
  - BCK-22: `card_url`;
  - PKG-5: #4 reads it against 0.10's extras.

- [ ] **Step 3: Mark the wiki plan replaced**

Append to the History blockquote on line 1 of `wiki/superpowers/plans/2026-12-03-config-and-cli.md`:
> **Replaced 2026-12-04** by the hotline repo's `docs/superpowers/plans/2026-12-04-config-and-cli.md` (PR #28). That plan ports to kubed-mcp 0.10 first, then carries Tasks 2–5 over with #3's patches. Read it, not this one.

Leave the rest of the page as it is.

- [ ] **Step 4: Run the checks**

Run: `ruff check . && ruff format --check . && pytest && python scripts/generate_wiki.py --check`
Expected:
- PASS. `tests/test_wiki.py` holds the wiki's naming rules.
- `git -C wiki status --short` lists exactly the four files.
- `grep -n "(proposed)" wiki/superpowers/specs/config.md` lists CFG-3, CFG-4, CFG-5, CFG-13, CFG-14 and CFG-15, and nothing else.

- [ ] **Step 5: Commit**

Leave the edits in the working tree. The job commits `wiki/` to the wiki's `issue-3` branch and moves the submodule pointer in this PR. Don't push the wiki's `master`: `wiki.yml` publishes it from `main` when the family merges.

---

## Spec coverage

| Requirement | Task |
|---|---|
| The port (Cli, health, `mcp.resolve`, no `serving`) | 1 |
| PKG-6, PKG-7 | Done (#13); `tests/test_packaging.py` holds them |
| PKG-10 (overtaken: the image serves http) | 1 (`test_the_image_serves_http_on_every_address`) |
| CFG-1 | The skeleton's `STRICT`; 2 (the backend models, `AgentEntry`'s checked extras); 3 (every section) |
| CFG-2 | 4 |
| CFG-3 | 4 (`url`, `approvals_url`, `conversations_url`; placeholders read as `x`); 2's resolution checks the filled URL |
| CFG-4 (Hotline's half) | 1 (the schema's property set); 2 (`backends`) |
| CFG-6 | The skeleton's fields; 3 |
| CFG-7 | The skeleton's fields; 3 (the address check) |
| CFG-8, CFG-9, CFG-14's `namespace` | 2 |
| CFG-10 | 1 (`Cli`); 5 (`test_serve_is_the_default_command`) |
| CFG-11 (amended) | 5 (`generated/`, `test_generated_is_current`) |
| CFG-12 (amended) | 1 (the first line prefixed once); 5 (the example loads, `hotline check`) |
| CFG-15 | 2; 5 (the example) |
| CFG-16 | 2 (`resolve`); 4 (the filled URL checked) |
| BCK-22 | 2 (`Backend.config`, `agent_fields`; `url_fields`) |
| BCK-27 | 2 (`resolve`, `BackendRegistry`, `Line.agent`) |
| CFG-5, CFG-13, CFG-14's `push_hosts` | Not built here: #6, and a later epic. CFG-5's text is amended by 6 |
| The spec amendments (CFG-4, CFG-5, CFG-11, CFG-12, the CLI section, PKG-10), the marks, and the replaced wiki plan | 6 |
