# AGENTS.md

Lightweight guide for coding agents working in `kubed-io/hotline`. Keep this file short,
concrete, and current — add a bullet under **Learned invariants** whenever a PR establishes
a rule that is easy to break by accident.

## What this repo is

`hotline` (`kubed-hotline`, package `kubed.hotline`, CLI `hotline`, image `kubed/hotline`)
is an A2A + MCP hub built on `kubed-mcp` (`kubed-io/quick-mcp`). It serves MCP and A2A on
the front and normalizes heterogeneous agentic backends into an A2A-style model.

The spec lives in the wiki submodule (`wiki/superpowers/specs/`); `wiki/Architecture.md`
is the overview.

## Layout

| Path | Owns |
|---|---|
| `kubed/hotline/main.py` | The whole composition: `components()`, `build`, and `cli`, the console script: kubed-mcp's `Cli`, with `member` and `hook` commands that parse their own arguments |
| `kubed/hotline/components.py` | Every `kubed.mcp.Component`: its config section, what it registers, its health |
| `kubed/hotline/config.py` | The config sections (`hub`, `a2a`, `members`, and the root's `backends`, `agents` and `notifiers`) |
| `kubed/hotline/domain/` | Pure models: cards, task states, content, records, commands, refusals; `notifications.py` (`Notification`, `Sender`) |
| `kubed/hotline/backends/` | The `Backend` interface, entry-point discovery, the registry, `openai_responses` |
| `kubed/hotline/notifiers/` | The `Notifier` interface, its entry-point group, `webhook`, the registry |
| `kubed/hotline/hub/` | `Hub` (the one service every front door calls), directory, records, turns |
| `kubed/hotline/mcp/` | The MCP front door: tools, the `a2a://` library (`library.py`: agents, tasks and the inbox), visibility, instructions, `hints.py` (a result's links, and Hotline's own writes of the gateway prefix) |
| `kubed/hotline/a2a/` | The A2A front door: wire models, the method table, routes |
| `kubed/hotline/http/` | The plain HTTP front door: `/agents` |
| `kubed/hotline/http/inbox.py` | `POST /inbox/refuse` (HTTP-6) |
| `kubed/hotline/http/events.py` | `POST /backends/{name}/events` (HTTP-7), public: a backend's signed events, handed to `Hub.job_event` |
| `kubed/hotline/backends/webhooks.py` | The Standard Webhooks signature (`verify`, `key_of`), pure (BCK-35) |
| `kubed/hotline/http/errors.py` | The plain routes' refusals: `refusals()`, the table of a refusal's type to its status, and `read_body` |
| `kubed/hotline/member_cli.py` | `hotline member join`, `heartbeat`, `take`, `ack`, `send` and `leave`, over HTTP or straight to the store |
| `kubed/hotline/hooks/` | `hotline hook claude <event>`: `claude.py` (Claude Code's input, events and output JSON), `session.py` (harness-neutral: bind or register, heartbeat, take, ack, leave), `state.py` (the per-session state file), `__init__.py` (`run`) |
| `kubed/hotline/workspace.py` | The namespace a session takes when it names none: `HOTLINE_NAMESPACE`, else its git remote's repository |
| `kubed/hotline/hub/members.py`, `hub/member_records.py` | `Members` (join, register, heartbeat, leave, roster) and the member records and claims it keeps |
| `kubed/hotline/http/members.py` | The `/members` routes |
| `kubed/hotline/mcp/membership.py` | `join` and `leave` (MBR-24, MBR-25), `MembershipView` and `MEMBER_TOOLS`; they translate to `Members`, and `McpComponent.register` calls its `register` |
| `kubed/hotline/hub/cleanup.py` | `shielded`, the bound on every shielded cleanup, and `CLEANUP_TIMEOUT` |
| `kubed/hotline/hub/jobs.py` | `Jobs`: a pending task's `check:`, `job:` and `unjob:` Docket timers (BCK-32), and their keys |
| `kubed/hotline/hub/notifications.py` | `Notifications` (the `lapse:` timer, MCP-32's release when a presence ends, and the notification series: `landed`, `repeat`, and the resume when a presence ends) and `NotificationTimers` (the `lapse:` and repeat timers), with the Docket key `lapse_key` and `PAUSES` |
| `kubed/hotline/caller.py`, `views.py` | The request's caller; the JSON every front door returns |
| `kubed/hotline/plugin/` | The bundled `hotline` skill (MCP-21), served by `mcp.add_plugin` and shipped as package data: no `__init__.py` |
| `scripts/requirements.py` | Exports runtime/build requirements from `pyproject.toml` for Docker |
| `scripts/generate_wiki.py` | A thin wrapper over `kubed.mcp.docs`: renders the wiki's `Tools`, `Resources`, `Configuration` and `Endpoints` pages from the live server |
| `generated/` | The config's JSON Schema and the OpenAPI document, written by `python -m kubed.mcp.generate kubed.hotline.main:create_app --write`. A test fails when they are stale |
| `examples/config.yaml` | An example config that loads. A test holds it |
| `tests/` | Unit tests, packaging/workflow guards, and wiki staleness checks |
| `wiki/` | GitHub wiki submodule (`kubed-io/hotline.wiki.git`); the spec is `wiki/superpowers/specs/` |

## Non-negotiable rules

1. **PEP 420 namespace:** `kubed/` must NEVER have an `__init__.py`. Every subpackage under
   `kubed/hotline` must be explicitly listed in `[tool.setuptools].packages` in
   `pyproject.toml`. `tests/test_packaging.py` enforces both.
2. **FastMCP through `kubed.mcp`:** Import FastMCP/MCP symbols through `kubed.mcp` rather
   than pinning `fastmcp` directly. `kubed-mcp` owns the FastMCP pin.
3. **Python 3.11 floor:** PRs test on 3.11 and 3.15; `main` and releases sweep 3.11–3.15.
   Avoid 3.12+ syntax.
4. **Wiki stays in sync:** Whenever tools, configuration or HTTP routes change, run
   `python scripts/generate_wiki.py`; it regenerates the `Tools`, `Resources`, `Configuration`
   and `Endpoints` pages. Hand-written prose for generated pages goes in `wiki/notes/<Page>.notes.md` (never
   `wiki/notes/<Page>.md`, which shadows the page).
5. **Changelog discipline:** Only edit `[Unreleased]` in `CHANGELOG.md` (short, user-facing
   lines). Never edit released sections or bump versions by hand. Internal-only PRs use the
   `no changelog` label.
6. **Public repository hygiene:** Never commit homelab hostnames, personal emails, internal
   cluster domains, or credentials. Use `example.com` in examples and docs.

## Local verification

```bash
pip install -e ".[test,build]"
ruff check .
pytest
python scripts/generate_wiki.py --check
python -m kubed.mcp.generate kubed.hotline.main:create_app --check
```

## Learned invariants

- **A blank names its work.** Unbuilt code raises `NotImplementedError("<spec rows>:
  kubed-io/hotline#<issue>")`. `grep -rn NotImplementedError kubed/` is what is left; fill a
  blank, and replace its skeleton test with the behaviour's own.
  `test_no_blank_of_issue_7_is_left` holds that #7's are all filled.
- **Components are the only wiring.** A new part is a `Component` in `components.py`, listed
  in `main.components()`. Its `__init__` does nothing, `register` gives the container recipes
  by type and builds nothing, and what it registers is imported inside `register`, so
  `hotline schema` loads no FastMCP (a test holds this).
- **Nothing is passed down by hand.** A class takes what it needs as annotated `__init__`
  parameters and the container builds it. A tool takes `Inject[T]`. A test swaps a part with
  `mcp.override(T, fake)`.
- **Front doors hold no rules.** MCP tools, A2A methods and HTTP routes translate their wire
  to a `domain` command, call `Hub`, and translate the answer. A refusal is a
  `domain.HotlineError` subclass, mapped per front door.
- **A backend is an entry point.** It subclasses `backends.Backend`, and its distribution
  names it in `[project.entry-points."backends.hotline.kubed.io"]`. Entry points exist only
  once the package is installed: use `pip install -e .`, never a bare `PYTHONPATH`.
- **Discovery is kubed-mcp's `Group`.** `backends.discovery.BACKENDS` plus Hotline's checks;
  the container builds a backend through `Implementations[Backend]`. A test adds a backend
  with `with BACKENDS.add(name, cls):`, never by editing entry points; `discover()` isn't
  cached, so the addition is seen only inside the block.
- **A notifier is an entry point** in `notifiers.hotline.kubed.io`, found by `NOTIFIERS`
  (kubed-mcp's `Group`), as a backend is; a test adds one with `with NOTIFIERS.add(name, cls):`.
- **`upstream/` is gone (#8).** A kubed-mcp feature Hotline needs before its release is
  asked for upstream, never stood in for here.
- **The image sets `ENV TRANSPORT=http`.** A plain `hotline` serves stdio (kubed-mcp's
  default); the container serves http.
- Never serve `/started`, `/health` or `/ready` yourself: kubed-mcp's health built-in owns them, and a duplicate route fails the boot.
- **A config check is a validator that quotes no value.** It goes on the model that owns the field and raises `ValueError`; kubed-mcp keeps its text as written. A check that reads two sections or two entries goes on the root section, which the composed config subclasses, and stays idempotent: kubed-mcp may validate it twice. An `{env: NAME}` reference reads `os.environ`, so a test sets it with `monkeypatch.setenv`.
- **A backend's methods get the resolved config, never an entry.** `resolve(entry, backend)` (BCK-27) fills the placeholders and applies the agent's `agent_fields`; the root validator runs it at load, so an unresolvable agent never boots.
- **A test never serves.** `cli([...])` with a config that loads runs the server and never returns, unless the command is `check` or `schema`. Load with `create_app({...})`, or with `load_config(...)` as `Cli` calls it.
- **A change to a route or to the config regenerates `generated/` in the same PR** (`python -m kubed.mcp.generate kubed.hotline.main:create_app --write`).
- **Records live in `hub/records.py`.** Only it builds a key or reads a TTL, every task, context and index write is a `Store.update` (a forgotten context is a `Store.delete`), and no module calls `Store.keys()`.
- **Hotline never registers `Store` or `Bus`.** kubed-mcp's store built-in does. Import them from `kubed.mcp.store` and `kubed.mcp.bus`. A record test takes the `engine` fixture, so it runs on memory and, in CI, on Redis.
- **A registration marks its name claim `by` its token hash** (`claim_name(..., by=)`), and a rename releases its old name with the old record's hash, so a racing registration of the same session that named it again keeps it (#53). A rewrite of a claim by its own key (`_renew`) keeps the mark.
- **A race test on the memory engine takes the `racy` fixture.** burner-redis never yields to the event loop, so without it concurrent writers never interleave and a missing compare-and-set passes.
- **`openai_responses` builds a URL under a configured one only with `_join`**, which keeps the configured query (Azure's `?api-version=`) at the end, and a failed turn's background cancel is `_exchange`'s one shielded cancel step: never a second `_post_cancel` in a new branch. `check` posts no cancel: the hub tells `cancel` for a failed check (BCK-33). `timeout` bounds one request, never a job (BCK-14).
- **An address is canonicalised only through `config.address()`** (`canonical`, `display`). Records and keys hold `<namespace>/<name>`. Messages and `/health` show `display`.
- **The caller is an address.** `Caller.agent` is always `<namespace>/<name>` (`caller._agent` parses the header and refuses with `BAD_AGENT`; `Caller`'s validator canonicalises), so `alice` and `default/alice` are one caller in every key and record. A sender is shown with `display` (`from`). A test that seeds through the hub and reads through a door seeds with the address.
- **A turn runs only as Docket work** (`Turns.enqueue`), or inside path A's own execution, never in a request handler (QUE-10). A path A task that waits in its conversation's queue (`Accepted.waits`) runs on Docket, and its execution only waits on it, bounded by `wait_seconds` (MCP-12); a task whose turn, first or resumed, returns pending (BCK-32) is waited on the same way, once `_waited` sees no runner holds it. Each such wait is `mcp/tools.py`'s `_settled`, whose cancel calls `Hub.withdraw`, shielded. Path A's runner key is `mcp:<request id>`, path B's `t:<tenant>:turn:<task_id>:<n>` (`work.turn(tenant, task_id, n)`).
- **A cancel from any replica reaches path B by `docket.cancel(runner_key)`** and path A over the bus topic `t:<tenant>:cancel:task:<id>`.
- **`run_turn` claims, marks sent, sends, then writes.** It writes the context (`set_cursor` / `forget_context`, shielded) *before* it applies the result, so a send that finds the task finished never copies a stale cursor.
- **Every shielded wait has a bound** (`CLEANUP_TIMEOUT`, 10 s), because nothing can cancel one: a cleanup goes through `hub/cleanup.py`'s `shielded(what, task_id)` (`task_id` None for a cleanup of no task), never a bare `CancelScope(shield=True)`. Its timeout raises nothing: it logs, and skips a `return` inside the block. The cursor write uses `anyio.fail_after(..., shield=True)`, whose `TimeoutError` fails the turn as a store error does, so the result is never applied. `Hub.stop` has one bound over its whole loop, not one per task, and writes every task before it tells any backend.
- **`run_turn` applies a result only while the task is `working` under its runner**, so a cancel that wrote first wins. It skips an answered turn, and a runner clears its own `runner_key` on every exit through its cleanup; a caller's cancel recovers the rest, such as a store error after the mark.
- **The hub replaces `pending_inputs`, never merges them.** An answer's write also requires its `input_id` to still be pending.
- **An ended task keeps no pending inputs:** every write that makes a task terminal sets `pending_inputs: []` (`_ended()`, `Hub.cancel`, `Hub.refuse`, `_interrupted`, `stop`, `_end_unrun`).
- **A `StoreConflict` that outlives kubed-mcp's retries** is the tool error "Hotline's store is busy; try again." before a task exists; once `deliver` has accepted one, its text names the task to read ("...; read a2a://tasks/<id>."), never a second send. Any other failure under `refusals()` is a fixed text too (`StoreUnavailable`'s, or one naming only its type): its own text may name a host.
- **The hub writes a context only through `claim_context`** (a compare-and-set from the latest task it read, made before the task is created) and `set_cursor`. Never `put_context`: it is a blind write for test setup. A claim is never released: a send cancelled between its claim and its create writes its task ended (`_unclaimed`, shielded, create-if-absent, only while the claim is still its own), so no cleanup can undo another sender's claim.
- **An agent tool goes through `mcp/tools.py`'s `deliver()`.** `send_message` reads its caller with `caller_of()` in its body, not `Inject[Caller]`: a path A worker has no per-call `Caller`, and there `caller_of()` reads the carried agent while a live request ignores `hotline-carried-*`.
- **Hotline's `TasksComponent` wraps kubed-mcp's inside `register`, and is last in `main.components()`.** Inside `register` so `hotline schema` loads no FastMCP; last so `HotlineVisibility` runs before kubed-mcp's header carry, which would turn a refusal into an internal error.
- **A backend failure shows the caller only `the agent's backend failed (<Type>)`.** The traceback is logged, redacted with the agent's secrets (CFG-2).
- **A turn's result is stored only through the hub's `_redacted`** (BCK-15, #103): the status, the agent's message, each pending input's `prompt` and `metadata`, and the artifacts lose URL userinfo and the agent's secrets, so every door shows them redacted. A new caller-visible `TurnResult` field joins it; an `input_id` or an option stays as given, since an answer names it.
- **Docket resolves only while serving.** `Turns` resolves it per use; nothing else takes `Docket` at construction.
- **Hotline serves no `agent://`:** kubed-mcp's PLUG-72 reserves it for plugins. An agent's card is `a2a://agents/{namespace}/{name}`, served by `A2ALibrary` (`mcp/library.py`), which `McpComponent` adds.
- **A library hook reads `caller_of()`, goes through `answered`, and misses with `NotFound()` for anything out of scope.** It never lets a store error's text out, and it applies the tenant and the selection itself (`scoped`), because folder reads and completions skip `on_read_resource` (quick-mcp#202).
- **A text that sends a model to the directory names `a2a://agents/_index.md`**, never `a2a://agents`: a folder's own address is a miss (RES-9). `HotlineVisibility` matches the `a2a` scheme in any case (`_a2a_path`), as kubed-mcp serves it.
- **`_identify` keeps a member this request already bound when the request carries no member headers:** a read nested in the `read_resource` tool, whose headers the tool call already stripped.
- **A2A refusals go through `a2a/errors.py`.** `CODES` maps a `HotlineError` to its JSON-RPC code, `refusals(taken)` renders a refusal with `text_for(WORDS)`, and it gives a store failure #35's fixed texts: "try again" before a task exists, "poll GetTask with id …" after. No JSON-RPC text quotes a header, the version, an unknown method's name, or a params value other than a task or context id, which a refusal names as on MCP. An agent or a method a text names is one the server knows: the configured agent the URL matched, or a method in `UNSUPPORTED`.
- **A route is `mcp.route`, one handler per path**: its `operationId` is the handler's name. A 400 with a JSON-RPC body is documented with `responses=`, and `errors=` documents kubed-mcp's `{error, detail}`.
- **A request body model with a required field carries an example that validates**, in its
  `json_schema_extra`: kubed-mcp's Endpoints page sends it in the `curl` line, and leaves
  `--json` out when a required field has no value. `tests/test_routes.py` holds it.
- **`tests/test_routes.py` requires a 4xx on every route Hotline declares.** `KUBED_MCP_PATHS` lists kubed-mcp's own routes, which answer none: `redocly.yaml`'s `operation-4xx-response: off` is for them.
- **A hub text that names an argument or a tool is a template:** `HotlineError.worded(template, **values)` with `Words`' placeholders, never an f-string. `str()` is MCP's words, and each door renders its own (`a2a.errors.WORDS`). A client's id is a value, never part of the template.
- **A message to a terminal task is `TaskTerminal`** (-32004 on A2A). A `submitted` or `working` task stays `TaskNotAcceptingInput` (-32602).
- **A2A reads only the caller's agent:** `caller.agent_of(request, default=A2A_ANONYMOUS)`. No other Hotline header is read or refused on A2A, which routes by its URL.
- **A client's task or context id is checked with `records.is_key_safe` before the store is asked.** One no key can hold is not found, never a store `ValueError`.
- **On the A2A wire an empty string is unset**, as protobuf's default is: `contextId`, `taskId`.
- **A completed task's A2A `status.message` is its latest agent message** (its last, when the agent wrote it), what a streaming client reads. The message stays in `history` too.
- **An agent tool is never registered.** `HotlineVisibility` copies `send_message`'s `Tool` per selected agent, and rewrites the call to `send_message` with `to` set before the tasks extension. Matching, naming and the unknown-agent text are `Directory`'s (`select`, `unknown`).
- **A member's address is the caller only when resolved from its key and token.** `_bind_member` (`mcp/visibility.py`) sets `BOUND_MEMBER` on the ASGI scope, and `caller.py` reads it; a raw `hotline-carried-member` is never trusted.
- **The inbox is read only through `Mail`, for a proven key.** `peek` and `message` take nothing, and `next` acks only what `_next` gave under `next_reader(key)`, never a hook's take. When a presence ends (`Notifications._ended`, for a leave or a lapse), `_release_next` acks what `next_reader(key)` still holds, so a member that read and stopped leaves its box empty; a store failure there is one WARNING by type and never blocks the end. A hook proves the member from `bound_key()` (set beside `BOUND_MEMBER` by `_bind_member` alone), else the key and token headers; anything less is the plain miss. A tool call refuses a bad proof with its text, a read misses plainly, and an entry `MailMessage` cannot parse is the plain miss and no folder row (`library.parsed`). Nothing after `Mail.next`'s take may fail the read: the retry would ack a message nobody saw, so the size is read before the take and a task that fails to start is logged by type.
- **A worker has no query string.** The mode and the selection reach it through the carry (`hotline-carried-tools`, `hotline-carried-agents`), as the agent does.
- **Every directory under `plugin/` that holds a file is in `packages`**, with
  package-data `["*"]`, and still has no `__init__.py`: setuptools' way to ship a data
  directory without a warning. `"*"` doesn't recurse, so a new subdirectory needs its own
  entry; `tests/test_packaging.py` builds the wheel and says so.
- **`BackendsComponent` holds the HTTP client's loggers** (`httpx2` at `WARNING`,
  `httpcore2` at `INFO`) through `mcp.logs.hold`: httpx2's request line quotes the whole
  URL, and an agent's `params` put secrets in its query; httpcore2's DEBUG traces show
  response headers. Never open them in a default.
- **Tests import shared fakes as `tests.fakes`** (`pythonpath = ["."]` in `pyproject`, so bare `pytest` finds them). They may import `fastmcp.Client`, `fastmcp.client.transports` and `fastmcp_tasks.client` directly, for the in-process client only: kubed-mcp ships no client. Production code still goes through `kubed.mcp`.
- **Path A's `accept` and `run_turn` are abandoned on cancellation through `Hub.abandon`, shielded, in `deliver`,** each by its own id: the first message's, or a resumed leg's `answer_id`. It never ends a sent turn, another runner's, or one whose latest user message is another request's. The redelivery wait is not abandoned: that turn is another runner's.
- **A path B `Hub.send` mints its id before `accept`, and ends its own unrun task on cancellation, shielded** (`_end_unrun`, under `abandon`'s `_unsent` with no runner). One `try` covers `accept`, `accepted` and `start`, never the wait: a queued turn outlives its caller's hang-up.
- **An end-to-end test fakes nothing inside Hotline.** `tests/served.py`'s `serving` overrides only `httpx2.AsyncClient` (with `client_for(mock.app)`) and runs the app's lifespan, so the real backend runs under the real Docket. Use it with `async with` in the test, never in a fixture: `StreamingASGITransport` opens its task group in the task that enters it.
- **Replica tests run on Redis only** (`tests/test_replicas.py`): replicas are a Redis deployment, and two memory apps in one loop share everything under one `store.prefix` (Docket keeps one burner-redis per `memory://` URL and loop), which no deployment can do. Every request in one names the same `Hotline-Agent`, because MCP's anonymous caller isn't A2A's.
- **Every caller of a task wait handles `WatchStopped`** (the bus closed as the server stops), and only `TaskRecords.wait` decides it: a None from the bus in under half the `timeout`, the record unchanged. A stream ends with `POLL_STOPPED`; a send, a redelivery wait and an `a2a://tasks/` read's `?wait=` return the task as it is. A `timeout` of 0 never raises.
- **A measured figure goes in CI's JUnit XML through `record_testsuite_property`**, never `record_property`: CI's `--junit-xml` is xunit2, which drops `record_property`.
- **Member records live in `hub/member_records.py`.** Only it, and `hub/records.py`, builds a key or reads a record TTL (every key, with its tenant, `t:<tenant>:name:…`); `Members` reads `ttl` and `join_ttl` only to hand them to `set_presence`. A member is keyed by `member_key`, never by its address; its box is `box_name(tenant, member_key)`.
- **A member's token is stored only as its SHA-256** and travels in `Hotline-Member-Token`, never `Authorization`. No text, log or refusal holds it.
- **Every member compare-and-set re-checks what it authorised:** the token hash, `left`, the name and the `member_id`, retrying on a mismatch. A claimant writes its record before it claims a name or an id, so a claim whose holder has no record can be taken over.
- **`Members` refuses a key that isn't `mbr_` plus 32 hex digits** (a `MemberNotFound`, a fixed 404) before any store call. Front doors hold no key rule.
- **`main.cli` is kubed-mcp's `Cli`.** `member` and `hook` are `Command(..., arguments=)`: `member_cli.arguments` and `hooks.arguments` fill the parser, and `execute` and `handle` run what it parsed. `run` parses the same grammar for tests and their seams. A hook's bad command line exits 1, never argparse's 2; a member's usage error exits 2 and echoes no token.
- **`A2A.default_agent` counts configured agents only:** `Directory.cards(members=False)`.
- **A send to a member is mail:** `Hub` arms the `expire:` timer at `members.answer_timeout`, records the task (with its `box`), then calls `Inbox.send(ttl=mail_ttl, max_age=mail_ttl)`, where `mail_ttl` is `members.message_ttl`, else `members.record_ttl`: the box lives `mail_ttl` after its latest message, and no message is taken past that age. `Mail` owns the Inbox and the `expire:` timer, whose box name and Docket key carry the tenant (`box_name`, `expire_key`); no store key starts with `inbox:`. A mail task never runs a turn.
- **No send makes its conversation busy** (MAIL-32): `_free_context` only checks that the conversation exists, and `_open` re-reads and claims again a lost claim, up to `CREATE_RETRIES`, then `StoreConflict`.
- **A waiting task queues no turn** (STA-18). A task behind its queue's head arms only its `queued:` fallback (`Turns.recheck`), before its create as every queue task does. Its turn is queued only by the head's leave (`TaskRecords.update`, the write that ends a task) and by the fallback (`Hub.requeue`), by `add`, so no run that isn't the head holds a `turn:` key and nothing waits for a queue in a worker; `_claim_and_run`'s check is a guard. `Hub.enqueue` still queues every other accepted turn. A test that seeds a queue task through `Hub.accept` outside serving gives the app a Docket (`tests.fakes.docketed`).
- **There is no reply; an answer is a send** (MAIL-3, MAIL-5, MAIL-33, MBR-5). The open mail tasks of a pair are found by `open:<A>:<B>` (`A` asks, `B` answers), in `hub/records.py`: a list each mail task joins at its create and leaves when it ends, however it ends; at most `OPEN_MAX` (100), the oldest dropped, and a failed join or leave is logged by type, never raised. `open:` lives `answer_timeout` + 60 s and `ans:` lives `hub.task_ttl`. The timer never touches the message. An answer by `task_id` is `Hub._answer_mail`, before the agent lookup, so it passes accepts and the selection; a second answer, or one to an ended task, is `TaskTerminal` (`ANSWERED`).
- **Direct-store mode refuses a memory store:** its members would die with the process, and any send that needs Docket (new mail, or a configured backend agent) is `NoScheduler`; an answer works. It loads the server's own config (`CONFIG_FILE`, or the same environment), or it doesn't know the configured agents or the member TTLs; `Directory` also hides a member under a configured agent's address, so a stray record never shadows it.
- **Path A parks at an input.** `Hub.park` says whether to, then `inputs.ask(record)` (`mcp/inputs.py`, imported as `forms`) returns the one form. A leg with `request_state` is a resume: it accepts the answer under `inputs.answer_id(mcp_task_id, turn, keys)`, never the carried id, which is the first message's. `request_state` carries the turn that asked, so a re-ask of the same input ids at a later turn is a new answer. A resumed leg looks up its own answer's message first and runs that turn (the claim makes it a no-op once run), so a leg redelivered between `accept` and the claim still runs it; otherwise it answers only a task still `input_required` at the asked turn. `forms.answered` keeps only the keys the task lists pending, with no state check: they stay listed until the answer's turn ends.
- **A parked task hears `tasks/cancel` only through `TaskCancels` and the park index** (`t:<tenant>:mcp:<id>`, `TaskRecords.park` and `parked`): a parked task runs no code for fastmcp-tasks' cancel to reach. `Hub.cancel_parked` only dismisses a task still in `input_required`; it cancels one answered since it parked and now working. A mail wait, or a waiting queue task's, cancelled on path A calls `Hub.withdraw`: `cancel`, shielded, a no-op while the hub is stopping, and it never raises.
- **`input:` timers are armed before the write** that makes a task `input_required` (`hub/inputs.py`, `InputTimers`), and act only on a task still at their turn.
- **An answer is `SendRequest.inputs`.** The hub validates every key and value against each `PendingInput.value_schema()` before anything is written, and a reply without inputs accepts every pending input. One answer is one user message, and the turn calls `Backend.answer` once with every answer.
- **A resumed result ends with `Answered: inputs={...}`** (`inputs.said`), built from the `inputs` data part of the reply that answered the resumed ask (`answers_of(record, turn)`), whoever sent it, never merged across turns. It is in `content` only: the view and `structuredContent` don't carry it.
- **A tool that stands in for a client capability is listed only without it** (DLV-6's `list_resources`, `HideApps`, and `cancel_task` for MCP tasks; `visibility.TASK_TOOLS`), and still runs when called by name.
- **A presence carries the token hash that set it** (MBR-15). `set_presence` and `drop_presence` act only on a presence holding the caller's hash; only a join or a registration (`takeover=True`) writes over another's. A heartbeat or a leave that finds another hash there passes it as `stale` (read with `presence_holder` before the record is read back), never `takeover=True`: a hash written after that read is a newer join's (#52).
- **Tenant is a required first parameter below the doors, never defaulted.** `DEFAULT_TENANT` is read only by `caller.py`, `a2a/rpc.py`, `a2a/mapping.py` (a `default` card declares no tenant), `member_cli.py` and tests, so a forgotten door fails loudly instead of leaking into `default`. The one exception is a backend's event lookup (`TaskRecords.job_task`, `Hub.job_event`), which reads the tenant from the `b:` index or the signed body.
- **Only `domain.tenant_key` formats a `t:` segment.** Every key, box, Docket key and bus topic goes through a records builder, `box_name`, `turn_key`, `queued_key`, `expire_key`, `input_key`, `mcp_task_key`, `series_key`, `repeat_key`, `lapse_key` (`hub/notifications.py`), `check_key`, `job_key`, `unjob_key` (`hub/jobs.py`) or `topic`: every key starts `t:<tenant>:` except the store's `changed:` topic, which wraps it (`changed:t:<tenant>:task:<id>`), and the `b:<backend>:` keys of a backend's events, built only by `records.backend_key`, which hold a tenant as a value (STA-1); `tenant_key` refuses a tenant that is not a slug.
- **`caller.tenant_of` is the one reader of a request's tenant**, and a worker takes it from the task, never from a header it could not have: path B's job is given the record's tenant as an argument; path A's `accept` takes it from the carry the request stamped, and the turn then runs in `a.record.tenant`.
- **An A2A request's tenant is `params.tenant`, checked against the header and `?tenant=`, and the agent 404 is judged in it** (the hinted tenant, `-32602` for a bad or conflicting one after the version and method checks); a card fetch has no body, so its bad tenant is `400`.
- **A configured agent is in every tenant unless its entry lists `tenants`, and only `BackendRegistry.agents_in` filters.** An empty list fails the load.
- **The selection is read once and matched once.** `caller.selection_of` is the one reader of `Hotline-Agents`/`?agents=` (every repeat joined with `,`; the carry keeps the joined text); `domain/selection.py` is the one grammar and owns its texts; `Directory.select` is the one matcher, over the configured agents, the members and the covered names an exact item names. A glob or label clash renames, never refuses; two exact items that clash are refused. `SelectionItem.matches` is reused by accept lists (#61).
- **An accept list is checked once, in `Directory.require`.** It reuses `domain.selection` (`accepts_of`), and sits between the card and the offline check, so a refused send is `NotAccepted`, an `UnknownAgent` with the ghost's text, before anything else could tell; `Hub.accept`'s catch turns it into an answer when one is open, or the several-open refusal (MAIL-33). `AgentCard.accepts` is never dumped. A door renders `NotAccepted` as `UnknownAgent`, except A2A's route `404`. Discovery is not filtered. Caller labels are used only when `Caller.bound`: any new door that proves a member (key and token) must pass `bound=True`, and a self-asserted address gets no labels.
- **`Notifications` never fails what caused it.** `present`, `absent`, `lapsed`, `landed` and `repeat` log their own errors by type and never raise (cancellation aside); with no Docket there is no timer, and no error. `present` and `absent` are called only from `Members`, `landed` only from `Hub._post`.
- **A hook never fails its session.** `hotline hook` exits 0 on every failure and never 2 (2 blocks a `Stop` or a prompt); stdout is empty then, and stderr is one `hotline hook: <fixed text>` line that names an unexpected error's type only. Exit 1 is a bad command line alone.
- **A hook acks only after its output is written.** It prints and flushes the mail, then acks; an ack that fails is `owed`, so the retake is acked and never shown again.
- **A subagent's hook does nothing.** An input with `agent_id` exits 0 before any call or state: the session's mail is the main agent's.
- **`SessionEnd` never leaves a joined member.** Its job's `member leave` owns it; only a self-registered member is left, then the state file is deleted.
- **A hook imports neither FastMCP nor the hub over HTTP** (`test_a_hook_loads_neither_fastmcp_nor_the_hub`), as it runs on every tool batch.
- **The state file is the only place a self-registered session's token is kept.** `0600` in a `0700` directory, never through a symlink; a joined member's token stays in the environment.
- **A hint never fails the send.** `hints.links` wraps its whole body: any failure building a link is one WARNING naming only the exception type, the `TaskView` goes out untouched, and cancellation still propagates. A failed inbox count (read only for `caller.bound`) drops only the inbox link; the task link stays (MCP-33).
- **Every address Hotline writes into a tool result, a refusal or a miss's reason is in the request's prefix** (GW-11): `refusals()` raises each text through `_refused`, `NO_A2A` is `hints.written` in `library.py`, `send_message`'s own text goes through `hints.written`, and the links are `resource_link`. kubed-mcp writes no path A result, no path A `ToolError` and no `NotFound` reason (0.13 writes a direct call's `ToolError`). Both writes are idempotent, so path B's second write is harmless.
- **A text that kubed-mcp serves unwritten names no absolute address:** an input-schema description and a library node's description (`resources/list`). The address goes in the tool's description or the instructions, which are written.
- **A member is proven per request, never per connection.** MCP 2026-07-28 has no session to bind. A tool call carries `member_id`, which `HotlineVisibility.on_call_tool` takes out (never for `join` or `leave`) before `_rewrite` and the tool's validation; headers win over it, and no schema or text names it. A `member_id` sent as null is a bad proof (`no such member`), never no proof: `_member_id_of` answers `NO_MEMBER_ID` only when the argument is absent. `Members.prove` decides: a runner-joined member is never proven by `member_id` (BOUND's text), as `join` refuses its `member_id` too. `member_id` is a credential: never a label, a view, a refusal or a log.
- **A read address is spent by its read.** `a2a://inbox/nxt_<32 hex>` is served by the `inbox/{message_id}` item, whose hook sends a grant to `Mail.redeem` before the message-id check (kubed-mcp 0.12 can't declare `inbox/_next/{grant}`). Only the grant's SHA-256 is stored (`grant_key`, `take_grant`: a compare-and-delete), for `members.join_ttl`, and a join ends every older one by its token hash. Anything not redeemable is the plain miss.
- **`mask_grants` writes `nxt_***` into the records of `GRANT_LOGGERS`** (`fastmcp.server.server`, `fastmcp.server.mixins.mcp_operations`, `fastmcp.server.providers.aggregate`, `kubed.mcp.resources`, `kubed.hotline.mcp.library`), which can quote a read's URI before its take. A filter sees only its own logger's records, so each is named by the name its module logs on, never its module path (kubed-mcp's `_libraries` logs on `kubed.mcp.resources`); `test_every_logger_that_quotes_a_read_masks_its_grant` holds the names. A new logger that can quote a URI joins the tuple. A trace keeps the full URI (`mcp.resource.uri`): accepted, as that read spends the grant.
- **`Members.renew` never fails its call,** and writes at most once per `RENEW_EVERY` (60 s) through `MemberRecords.renew_presence`, a compare-and-set that touches only a lapsed presence or this token's old one (`join_ttl` for a runner-joined member, `ttl` otherwise). It never writes the record, so a record lives `members.record_ttl` from its last write. A renewal calls `Notifications.present`, so a header-proven read keeps its `lapse:` timer current.
- **`join` and `leave` are no agent's name** (`domain.MEMBER_TOOLS`): the `agents` mode lists them beside the agent tools, which `Directory` names by alias or name. A configured agent of either name fails the load, a member join or registration is refused with `that name belongs to a Hotline tool`, and a derived name or a covered name's adoption skips them. A new listed tool whose name is a slug joins the tuple.
- **A presence a join or registration starts never outlives a leave.** `leave` by `member_id` reads the newest record, so it can land between the join's record write and its presence: `_begin` reads the record back after `set_presence` and drops its own presence when the record has left.
- **A member's task is told each settled state once, inline or by mail** (MAIL-22). `notice` is the key that proved the sender (`Caller.member_key`: `BOUND_KEY` live, `hotline-carried-member-key` on a worker; the route's own key), so a notice follows a rename and never reaches whoever takes the old name; `Notices.post` puts the notice in the box under the member record's current address. `TaskRecords.update` mails a write that settles a `notice` task once its call has returned (`told` set), and a door that returns a member's task calls `Hub.returned` with what it returned, shielded, however it ends: `Hub.send` for path B, `tools.deliver` for path A. A new door that sends for a proven member does the same, or its sender's later states are never mailed.
- **A series repeats only through `Notifications.repeat`.** A repeat's timer is keyed by `repeat_key` with the series' id and number. It arms the next before it advances the series by compare-and-set. It sends nothing when the series moved on, nothing waits, or the member is present. A notifier failure is one WARNING by type, and it never fails a send.
- **A check stores its result only through `_store_result`**, guarded by `working` at that turn with that `job` (BCK-33), and an applied one drops only `job:` (`Jobs.drop(..., limit=True)`): never the `check:` it runs under, as Docket's cancel cuts a running execution (BCK-32). A check whose write lost tells the backend no cancel: whoever ended the task tells it. Its pauses are `jobs.pause`, which clamps a `check_after` (inf included) to 2–60 s.
- **An event acts only on a task of an agent on its backend, `working` on its `job`** (`Hub._event_task`: the `b:` index, else a whole response's `hotline_tenant` and `hotline_task_id`; BCK-35). A whole response goes through `Line.check(payload=)` and `_store_checked(event=True)`, the check's guard, so the first write wins; an applied one drops `check:` and `job:`, as an event runs under neither. An id-only or unfinished one arms `Jobs.check_now`. A delivery forgets only a note it wrote (`noted`), on any failure after it, a cancellation too.
