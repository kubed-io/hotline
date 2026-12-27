# The AI Catalog: Implementation Plan (#158)

> **History.** Planned on 2026-12-27 on the branch `issue-158`, against `issue-169`, from #158's
> spec. The epic's agent approved that spec for Dr K and then asked for one addition: a base whose
> host is an IPv6 literal writes each `:` as `-`. #158 is wave 2 of epic #169. This plan builds
> decision 8 of the epic's plan (`2026-12-27-agents-on-other-servers.md`). The spec is in the
> wiki's `superpowers/specs/`: A2A-24 and A2A-25 are new in `a2a.md`, and three rows name the
> catalog in a clause marked *(proposed)*: A2A-6 points to A2A-24, AUTH-2 (`auth.md`) lists it among
> its doors, and TNT-12 (`tenants.md`) among the discovery that no accept list filters.
>
> The epic's agent answered the one question: outside `default`, an identifier names its tenant
> (`tenant-in-identifier`). It confirmed these calls of mine:
> - `specVersion` is `"0.9"`;
> - identifiers follow the catalog's order, `urn:air:{publisher}:{name}:{kind}`, not the A2A
>   draft's;
> - a test of the spec's MUSTs stands in for a schema;
> - it is a Level 1 catalog, with no `host` and no `representativeQueries`.
>
> Approving the plan, the epic's agent added Task 3: CFG-7 refuses, at load, an `a2a.public_url`
> that isn't an absolute `http(s)` URL with a host, in place of the sub-issue I had offered. The
> catalog needs that setting, and without the check such a value makes the catalog a 500. It also
> let stand the publisher a DNS host `2001-db8--1` shares with `[2001:db8::1]`, since only an
> operator could make that collision, and only against their own server.
>
> The approved sketch had four tasks for the catalog. This plan has two, because the generated pages and the docs
> go with the task that changes them. The sketch's new `a2a/catalog.py` became the existing
> `a2a/wire.py` and `a2a/mapping.py`:
> - the catalog's models are A2A wire models;
> - the builder maps directory cards to the wire, as `card_of` does;
> - `mapping.py` is one of the few modules that may read `DEFAULT_TENANT` (AGENTS.md).
>
> The spec carries no history: this plan holds the order and the decisions.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `GET /.well-known/ai-catalog.json` lists a tenant's configured agents as an AI Catalog.
Each entry links to that agent's A2A card.

**Architecture:** a pure builder in `a2a/mapping.py` turns directory cards into the wire models in
`a2a/wire.py`. `A2A.catalog` reads the directory, and one route in `a2a/routes.py` serves the
result. That route reads the tenant and touches the caller's inbox through the card routes' own
`card_request_or_400`.

**Tech Stack:** Python 3.11+, pydantic, Starlette, kubed-mcp's `mcp.route`, pytest. No new
dependency: the host is read with `urllib.parse.urlsplit`.

**Spec:** the wiki's `superpowers/specs/a2a.md` (A2A-6, A2A-24, A2A-25), `auth.md` (AUTH-2),
`tenants.md` (TNT-12) and `config.md` (CFG-7's `public_url` check).

The plan is small enough to build without subagents.

---

## Design

### Decided

1. **The models are `wire.CatalogEntry` and `wire.AiCatalog`, subclasses of `wire.Wire`.** Its
   camelCase alias generator gives `displayName` and `specVersion`.
   - `CatalogEntry` has `identifier: str`, `type: str`, `url: str`, `display_name: str` and
     `description: str`.
   - `AiCatalog` has `spec_version: str` and `entries: list[CatalogEntry]`.
   - Both are dumped as a card is, with `model_dump(mode="json", by_alias=True,
     exclude_none=True)`.
2. **The builder lives in `a2a/mapping.py`, beside `card_of`, and is pure:**
   - `identifier_of(base_url: str, tenant: str, namespace: str, name: str) -> str` builds A2A-25.
     The host is `urlsplit(base_url).hostname`, which lowercases it and drops the brackets and
     the port. Then `.replace(":", "-")`, which matters only for an IPv6 host. The tenant comes
     first in the path only when `tenant != DEFAULT_TENANT`.
   - `catalog_of(cards: Sequence[AgentCard], *, base_url: str, tenant: str) -> wire.AiCatalog`
     builds A2A-24's body from cards it is given, in their order, and filters nothing.
   - `displayName` is `card.title`, the same value the A2A card puts in its `name`.
3. **`mapping.py` owns the catalog's constants.** They are `CATALOG_VERSION = "0.9"`,
   `CATALOG_TYPE = "application/ai-catalog+json"` and `CARD_TYPE = "application/a2a-agent-card+json"`.
   `CARD = "/.well-known/agent-card.json"` moves there from `routes.py`, which imports it, so
   the card routes and the catalog's `url` share one path. `mapping` can't import `routes`, since
   `routes` imports `service`, and `service` imports `mapping`.
4. **`A2A.catalog(self, tenant: str, *, base_url: str) -> wire.AiCatalog`** (`a2a/service.py`)
   reads `self._hub.directory.cards(tenant, status="all", inboxes=False)`, keeps each card whose
   `status != "offline"`, and returns `catalog_of(...)`.
   - That is A2A-24's list: the cards A2A-5 serves, since `Directory.online` refuses only an
     `offline` configured agent. `status="online"` would drop a `busy` one, whose card is
     served.
   - #168 makes an unresolved agent `offline`, and this filter then leaves it out with no code
     here.
   - It is the only place the catalog's agents are chosen. When #159 adds agents read from other
     servers' catalogs, that work keeps them out of this list.
5. **The route is `ai_catalog`**, registered after `default_agent_card` in `routes.py`'s
   `register`:
   ```python
   @mcp.route(
       "GET",
       "/.well-known/ai-catalog.json",
       response=wire.AiCatalog,
       errors={400: BAD_TENANT_CARD},
       parameters=[TENANT, TENANT_QUERY, NAME, NAME_QUERY],
       tags=["a2a"],
   )
   ```
   - Its docstring, which becomes the Endpoints page's summary, is `An AI Catalog of the tenant's
     configured agents, each a link to its A2A card.`
   - It calls `card_request_or_400` (the tenant, its `400`, and the touch: MAIL-23), uses only
     `read.tenant`, and answers `JSONResponse(..., media_type=CATALOG_TYPE)`.
   - Its 400 gives `tests/test_routes.py` the 4xx that every route needs.
   - If kubed-mcp's `mcp.route` lets a route name its response media type, document the 200 as
     `CATALOG_TYPE`. Otherwise the document keeps kubed-mcp's `application/json` and the header
     still says `CATALOG_TYPE`.
6. **`a2a.public_url`'s `doc`** (`config.py:156`) becomes `The base URL the cards and the catalog
   advertise; the request's own when unset.` This regenerates `generated/` and
   `wiki/Configuration.md`.

### Global Constraints

- Python 3.11 floor; no 3.12+ syntax. No new dependency.
- `DEFAULT_TENANT` is read only in `mapping.py` among the files this plan touches (AGENTS.md).
- No task changes a file under `.github/`.
- Each task builds its own rows and takes their *(proposed)* off: A2A-25 in Task 1; in Task 2
  A2A-24 and the marked catalog clauses of A2A-6, AUTH-2 and TNT-12; in Task 3 CFG-7's
  `public_url` sentence.
- Each task keeps true the `AGENTS.md` lines and the wiki pages that describe what it changes.
- The checks every task passes:
  - `ruff check .`
  - `ruff format --check .`
  - `pytest`
  - `python scripts/generate_wiki.py --check`
  - `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`
  - model-docs' check (`python3 <model-docs>/scripts/check.py wiki/superpowers/specs`, the script
    of the ultrapowers plugin's `skills/model-docs`): `ok`, or only the four `Specification.md`
    link problems the base has.

### Review Focus

1. **An IPv6 base**, with and without a port or a path, gives the publisher `2001-db8--1`
   (Task 1).
2. **A base with a path and a mixed-case host**, such as `a2a.public_url:
   https://Hub.Example.com:8443/hotline/`. The `url` stays under the prefix with no doubled slash,
   and the identifier's host is `hub.example.com` with no port (Tasks 1 and 2).
3. **A tenant's entry fetched as given:** a client follows a `?tenant=acme` `url` with no tenant
   header and gets the `acme` card (Task 2).
4. **A disabled agent, an agent outside the tenant and an inbox** are all left out, and a tenant
   with no agent gets `entries: []`, not a missing key (Task 2).
5. **Nothing of the backend leaks:** an entry has exactly the five keys, and the body has no
   backend kind or URL (Tasks 1 and 2).

Left out, by the approved spec: a DNS host spelt `2001-db8--1` and the literal `[2001:db8::1]`
share a publisher. An `a2a.public_url` with no host can't reach the catalog once Task 3 refuses it
at load.

---

### Task 1: The catalog's models and its builder (A2A-25)

**Files:**
- Modify: `kubed/hotline/a2a/wire.py` (`CatalogEntry`, `AiCatalog`),
  `kubed/hotline/a2a/mapping.py` (the constants, `identifier_of`, `catalog_of`, its module
  docstring), `kubed/hotline/a2a/routes.py` (import `CARD` from `mapping`)
- Create: `tests/test_a2a_catalog.py`
- Spec: `a2a.md`: take A2A-25's *(proposed)* off.

**Interfaces:**
- Produces:
  - `wire.CatalogEntry`, `wire.AiCatalog` (Decided 1);
  - `mapping.identifier_of(base_url, tenant, namespace, name) -> str` and
    `mapping.catalog_of(cards, *, base_url, tenant) -> wire.AiCatalog` (Decided 2);
  - `mapping.CARD`, `CARD_TYPE`, `CATALOG_TYPE` and `CATALOG_VERSION` (Decided 3).

**Seams:**
- **`identifier_of`**, A2A-25 alone. Its tests catch a wrong order, a tenant named in `default`
  or missing elsewhere, a host left in its own case or with its port, and a colon left in an IPv6
  host.
- **`catalog_of`**, over `domain.AgentCard`s built in the test (`kind="openai_responses"`,
  `status="online"`, `skills=[]`). Its tests catch:
  - a wrong `url` or `type`, or a `?tenant=` in `default`;
  - an identifier that moves with a title, a description, skills or a backend;
  - a key beyond the five;
  - a body that breaks one of the catalog spec's MUSTs.

- [ ] **Step 1: Write the failing tests** in `tests/test_a2a_catalog.py` (`pytestmark =
  pytest.mark.unit`). `HUB = "https://hub.example.com"`.
  - `test_an_identifier_in_default`: `identifier_of(HUB, "default", "default", "bubbles") ==
    "urn:air:hub.example.com:default/bubbles:a2a"`.
  - `test_an_identifier_outside_default_names_its_tenant`: `identifier_of(HUB, "acme", "ops",
    "a") == "urn:air:hub.example.com:acme/ops/a:a2a"`, and one agent in `default` and in `acme`
    gets two different identifiers.
  - `test_the_publisher_is_the_lowercased_host_without_its_port`:
    `identifier_of("http://Hub.Example.COM:8443/hotline", "default", "ops", "a") ==
    "urn:air:hub.example.com:ops/a:a2a"`.
  - `test_an_ipv6_host_writes_its_colons_as_hyphens`, parametrized over
    `"https://[2001:db8::1]"`, `"https://[2001:DB8::1]:8443"` and
    `"https://[2001:db8::1]:8443/hotline"`: each gives
    `"urn:air:2001-db8--1:default/bubbles:a2a"`.
  - `test_an_entry`: `catalog_of([bubbles], base_url=HUB, tenant="default")` dumps (by alias,
    no `None`) exactly `{"specVersion": "0.9", "entries": [{"identifier":
    "urn:air:hub.example.com:default/bubbles:a2a", "type": "application/a2a-agent-card+json",
    "url": "https://hub.example.com/agents/default/bubbles/.well-known/agent-card.json",
    "displayName": "Bubbles", "description": "Blows bubbles."}]}`.
  - `test_an_entry_outside_default_links_its_tenants_card`: with `tenant="acme"` the `url` is
    `https://hub.example.com/agents/default/bubbles/.well-known/agent-card.json?tenant=acme`.
  - `test_an_identifier_ignores_what_the_agent_says_and_runs_on`: two cards with the same address
    and a different title, description, skills and kind give the same identifiers, in `default`
    and in `acme`.
  - `test_the_order_is_the_cards_and_no_card_is_none`: three cards keep their order, and
    `catalog_of([], ...)` dumps `{"specVersion": "0.9", "entries": []}`.
  - `test_the_catalog_keeps_the_specs_musts`, over three cards in two namespaces:
    - `specVersion` matches `^\d+\.\d+$`;
    - every entry has `identifier` and `type`, and exactly one of `url` and `data`;
    - every entry's keys are exactly the five of `test_an_entry`;
    - the identifiers are unique;
    - `json.dumps(dump, allow_nan=False)` succeeds.
- [ ] **Step 2: Run them:** `pytest tests/test_a2a_catalog.py`. They fail on the import.
- [ ] **Step 3: Implement** Decided 1 to 3. `routes.py` imports `CARD` from `mapping` instead of
  defining it.
- [ ] **Step 4: Run `pytest` whole.** `tests/test_a2a_cards.py` passes unchanged.
- [ ] **Step 5: Spec.** Take A2A-25's *(proposed)* off.
- [ ] **Step 6: The checks** (Global Constraints).

### Task 2: The route (A2A-24)

**Files:**
- Modify:
  - `kubed/hotline/a2a/service.py` (`A2A.catalog`);
  - `kubed/hotline/a2a/routes.py` (`ai_catalog`, and the module docstring names A2A-24);
  - `kubed/hotline/config.py:156` (Decided 6).
- Test:
  - `tests/test_a2a_catalog.py`;
  - `tests/test_routes.py`: `A2A_PATHS` gains `"/.well-known/ai-catalog.json"`; in
    `test_a2a_off_serves_no_a2a_route` a fetch of it is `404` too; and a row of
    `test_only_a_card_fetch_with_a_name_makes_its_inbox` is `("GET",
    "/.well-known/ai-catalog.json", None, 200, "ops/cron@.a2a")`;
  - `tests/test_signin.py`: `DOORS` gains `("GET", "/.well-known/ai-catalog.json", None)`.
- Regenerate: `python -m kubed.mcp.generate kubed.hotline.main:create_app --write` and
  `python scripts/generate_wiki.py`. This changes `generated/`, `wiki/Endpoints.md` and
  `wiki/Configuration.md`.
- Docs:
  - `wiki/Deployment.md`, the `a2a.public_url` bullet under "Behind a proxy": unset, a card's URLs
    and the catalog's identifiers follow the request's `Host` header. Two Hotlines behind one host
    share a publisher (A2A-25), so give each its own host.
  - `wiki/Getting-Started.md`: after the card's `curl` (line 44), one line,
    `curl -s http://127.0.0.1:8000/.well-known/ai-catalog.json`, which lists every agent with a
    link to its card.
  - `AGENTS.md`: Decided 7.
  - `CHANGELOG.md` `[Unreleased]` `### Added`: "`GET /.well-known/ai-catalog.json` is an AI Catalog
    of the tenant's agents, each a link to its A2A card."
- Spec: take the *(proposed)* off A2A-24 and off the catalog clauses of A2A-6 (`a2a.md`), AUTH-2
  (`auth.md`) and TNT-12 (`tenants.md`).

**Interfaces:**
- Consumes: Task 1's `mapping.catalog_of`, `mapping.CATALOG_TYPE` and `wire.AiCatalog`.
- Produces: `A2A.catalog(tenant, *, base_url) -> wire.AiCatalog` (Decided 4) and the route
  `ai_catalog` (Decided 5).

**Seams:**
- **`GET /.well-known/ai-catalog.json`** over `httpx2.ASGITransport` on `create_app(...)`, as
  `tests/test_a2a_cards.py`'s `client` does. Its tests catch:
  - a wrong agent listed or left out;
  - a wrong tenant, or a tenant's `400` missing;
  - a `url` that doesn't fetch its card;
  - a wrong media type;
  - a body that names a backend.
- **The existing door tables:** `tests/test_routes.py`'s `A2A_PATHS` and its card-touch
  parametrization, and `tests/test_signin.py`'s `DOORS`. They catch the route missing from the
  OpenAPI document, served with A2A off, not touching a named caller's inbox, or open without a
  bearer.

- [ ] **Step 1: Write the failing tests** in `tests/test_a2a_catalog.py`.
  - The roster is `tests.conftest`'s `AGENTS` (`assistant`, and `reviewer`, which is disabled),
    plus:
    - `ops/a`;
    - `ops/billing` with `"tenants": ["acme"]`.
  - The app is `create_app({"backends": BACKENDS, "agents": roster, "a2a": {...}})`.
  - `docs`'s inbox is touched in `default` (`Inboxes.touch(DEFAULT_TENANT, "docs")`).
  - The base is `http://test`, so the host is `test`.

  The tests:
  - `test_the_catalog_lists_the_tenants_online_configured_agents`:
    - it answers `200`, and its `content-type` starts with `application/ai-catalog+json`;
    - `specVersion` is `"0.9"`;
    - the identifiers are exactly `["urn:air:test:default/assistant:a2a",
      "urn:air:test:ops/a:a2a"]`, so no `reviewer`, no `billing` and no `docs`;
    - the first entry is `{"identifier": "urn:air:test:default/assistant:a2a", "type":
      "application/a2a-agent-card+json", "url":
      "http://test/agents/default/assistant/.well-known/agent-card.json", "displayName":
      "assistant", "description": "A general assistant."}`.
  - `test_a_tenants_catalog`, parametrized over `?tenant=acme` and `Hotline-Tenant: acme`:
    - the identifiers are `urn:air:test:acme/default/assistant:a2a`,
      `urn:air:test:acme/ops/a:a2a` and `urn:air:test:acme/ops/billing:a2a`, in that order;
    - every `url` ends `?tenant=acme`.
  - `test_each_entry_url_is_its_card`: in `default` and in `acme`, a GET of each entry's `url`
    (its path and query) with no tenant header answers `200`. The card's `name` is the entry's
    `displayName`. In `acme`, the card's `supportedInterfaces[0].tenant` is `"acme"`.
  - `test_a_tenant_with_no_agent_has_no_entries`: when every agent lists `"tenants": ["acme"]`,
    `default`'s body is `{"specVersion": "0.9", "entries": []}`.
  - `test_a_bad_tenant_is_a_400`: `Hotline-Tenant: Not A Slug` and `?tenant=Not%20A%20Slug` each
    answer `400`, with `error` `invalid_request` and no `Not A Slug` in the text, as
    `tests/test_a2a_cards.py`'s `test_a_bad_tenant_on_a_card_fetch_is_a_400` holds for a card.
  - `test_the_catalog_names_no_backend`:
    - the body's text contains none of `openai_responses`, `agents.example.com` or `backend`;
    - every entry's keys are exactly the five.
  - `test_the_catalog_follows_the_public_url`: with `a2a.public_url:
    "https://Hub.Example.com:8443/hotline/"`:
    - the first `url` is
      `https://Hub.Example.com:8443/hotline/agents/default/assistant/.well-known/agent-card.json`;
    - its identifier is `urn:air:hub.example.com:default/assistant:a2a`.

  Add the three table rows in `tests/test_routes.py` and `tests/test_signin.py` (Files).
- [ ] **Step 2: Run them:** `pytest tests/test_a2a_catalog.py tests/test_routes.py
  tests/test_signin.py`. The route tests fail with a `404`.
- [ ] **Step 3: Implement** Decided 4 to 6.
- [ ] **Step 4: Regenerate** (Files), then run `pytest` whole.
- [ ] **Step 5: Docs and spec** (Files), with the four *(proposed)* marks off.
- [ ] **Step 6: The checks** (Global Constraints).

### Task 3: `a2a.public_url` at load (CFG-7)

**Files:**
- Modify: `kubed/hotline/config.py` (a validator on `A2ASettings`, which owns the field)
- Test: `tests/test_config.py`
- Docs: `CHANGELOG.md` `[Unreleased]`, under `### Changed`: "An `a2a.public_url` that isn't an absolute `http://` or `https://` URL with a host now
  fails the load."
- Spec: `config.md`: take the *(proposed)* off CFG-7's `public_url` sentence.

**Interfaces:**
- Consumes: nothing from Tasks 1 and 2. This task stands alone.
- Produces: `A2ASettings._public_url_is_absolute`, a `@model_validator(mode="after")` that
  returns `self`.

**Decided:**
- None and `""` pass. `public_base` already reads `""` as unset, and a blank `A2A_PUBLIC_URL` is
  common in a chart.
- Any other value is split with `urllib.parse.urlsplit`, and its `.port` is read in the same
  `try`. Any `ValueError` there becomes the one refusal, because one of them, the port's for
  `"https://h:abc"`, quotes the value.
- The value is refused unless its `scheme` is `http` or `https` and its `hostname` is set.
- The text is `a2a.public_url must be an absolute http:// or https:// URL with a host`. It names
  the setting whatever location kubed-mcp prefixes, and quotes no value (CFG-1, AGENTS.md's
  config-check invariant). A path and a query are allowed.
- It changes no field and no `doc`, so `generated/` and `wiki/Configuration.md` stay as they are.
  Their checks prove it.

**Seams:**
- **The config load**, through `tests/test_config.py`'s `agents(AGENT, a2a={...})`, as
  `test_default_agent_is_an_address` does. Its tests catch:
  - a bad value that loads;
  - a refusal that doesn't name `a2a.public_url`;
  - a refusal whose text quotes the value;
  - a good URL refused.

- [ ] **Step 1: Write the failing tests** in `tests/test_config.py`:
  - `test_a_public_url_that_is_no_absolute_http_url_fails_the_load`, parametrized over
    `"hub.example.com"`, `"/x"`, `"ftp://example.com"`, `"https://:8443/x"` (no host), `"https://[::1"` and
    `"https://hub.example.com:abc"`. Each raises `ValueError` matching
    `r"a2a\.public_url must be an absolute http:// or https:// URL with a host"`, and the bad
    value isn't in the error's text.
  - `test_an_absolute_public_url_loads`, parametrized over `"https://hub.example.com/hotline"`,
    `"http://127.0.0.1:8000"`, `"https://[2001:db8::1]:8443/"` and `""`. Each loads, and
    `config.a2a.public_url` is the value as given.
- [ ] **Step 2: Run them:** `pytest tests/test_config.py -k public_url`. The refusals fail: each
  value loads.
- [ ] **Step 3: Implement** the validator (Decided).
- [ ] **Step 4: Run `pytest` whole.** No test or example config sets a `public_url` that is
  refused: `examples/config.yaml`'s test holds the example.
- [ ] **Step 5: Docs and spec** (Files).
- [ ] **Step 6: The checks** (Global Constraints). `python -m kubed.mcp.generate
  kubed.hotline.main:create_app --check` and `python scripts/generate_wiki.py --check` pass with
  no regeneration.

### Decided 7: what AGENTS.md gains (Task 2)

- In the invariant "A send on MCP needs a name": "A2A's JSON-RPC handler and card routes" becomes
  "A2A's JSON-RPC handler, card routes and catalog".
- In the Layout row of `kubed/hotline/a2a/`: "The A2A front door: wire models, the method table,
  routes, and the AI Catalog (`mapping.catalog_of`, A2A-24)".
- A learned invariant: "**The catalog lists configured agents only** (A2A-24): `A2A.catalog` is
  the one chooser: `Directory.cards(tenant, status="all", inboxes=False)` without the `offline`
  ones, the cards A2A-5 serves. An agent read
  from another server's catalog stays out of it. Only `mapping.identifier_of` builds an
  identifier (A2A-25), from the base's host, the tenant and the address, and never from a title,
  a description or a backend, so an identifier stays the same."
