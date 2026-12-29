# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

<!--
  These ARE the release notes. One SHORT line per entry, written for a user —
  never a paragraph. Say what someone can now do, not how it was built and not
  why. Internal work (CI, refactors, tests, docs) usually takes the
  `no changelog` label instead.

  ONLY EVER EDIT THE [Unreleased] SECTION. Every section below it is immutable.
  publish.yml (duplocloud/version-bump) rolls [Unreleased] into a dated version
  section at release time.
-->

## [Unreleased]

### Changed

- Answering mail with `send_message` no longer echoes your answer back: the result's `message` is null.

## [0.13.0] - 2026-12-29

### Added

- `send_message` takes `needs_answer: false` for mail to an inbox that wants no answer: the call returns at once, and the task completes when the message is read.
- `send_message` takes `also_answers`, so that one answer settles several messages from the same sender.
- A message in the inbox says whether it needs an answer (`needs_answer`).

### Changed

- Reading a message restarts its time limit: there is the full `mail.answer_timeout` to read it, then the full time again to answer it.
- `mail.answer_timeout` is 12 hours by default, up from 1 hour, and an MCP task of `send_message` lives 25 hours.
- **BREAKING:** Mail that runs out of time fails with `not read by <agent>` or `read by <agent>, not answered`, in place of `no answer from <agent>`.
- `mail.answer_timeout` can be raised alone, to a week for example: `hub.task_ttl` and `mail.inbox_ttl` no longer have to be raised with it.
- The directory says how long an inbox's mail waits to be read, and the `hotline` and `listen` skills how long there is to answer it.
- **BREAKING:** Upgrade every replica on a shared Redis store together: 0.12 can't read a task that this version wrote.
- A send that waits for mail is polled less the longer it waits, up to every 30 seconds, not every second.
- **BREAKING:** a message in your inbox has `conversation_id` instead of `context_id`, and so has its row's `_meta`; an outcome keeps `context_id`.
- `send_message` with the `context_id` of a conversation another agent started with you says whose it is.

### Fixed

- Every line a listener gets says to read `a2a://inbox/next` until its message is null, so no message is read twice.

## [0.12.1] - 2026-12-28

### Fixed

- A cookie set by one agent's server is no longer sent on later requests, so it can't reach another agent.

## [0.12.0] - 2026-12-28

### Added

- Hotline reads other servers' AI Catalogs (`catalogs`), and their A2A agents appear in their own namespace.
- `GET /.well-known/ai-catalog.json` is an AI Catalog of the tenant's agents, each a link to its A2A card.
- A token, an `events_secret` or a `params` value may be `file://PATH`, and a token file is read again when it changes, with no restart.
- Configure an agent on any A2A 1.0 server with `kind: a2a` and its card's address.
- kagent's tool approvals and questions can be answered through Hotline.
- On claude.ai, attach "Agents" or "Inbox" to put its list in the chat.

### Changed

- **BREAKING:** `{env: NAME}` is refused; write `env://NAME`.
- An env var's text is used as written, no longer trimmed.
- A missing credential no longer stops the server. It stops only its backend's requests, or takes only its agent offline.
- **BREAKING:** An `a2a.public_url` that isn't an absolute `http://` or `https://` URL with a host now fails the load.
- **BREAKING:** A web chat known as `<name>@claude` or `<name>@gemini` is now `<name>@claude-ai` or `<name>@gemini-web`. Its open mail and conversations stay at the old address: add `client=claude&resources=off` (or `client=gemini&resources=off`) to the connector's address to reach them, and until it lapses the name shows both full addresses.
- **BREAKING:** `kubed.hotline.backends` no longer has `EnvRef`, for a backend package that imports it.
- A backend package's `cancel` is now called after every failed turn or check, even when nothing is left running.
- Requires `kubed-mcp` 0.19.

## [0.11.0] - 2026-12-28

### Changed

- The prompt `inbox` is now `check-mail`: what it does, and no longer the name of the folder beside it.
- A web chat that shows its model no server instructions, such as Gemini, reads in the tools' own descriptions how to find agents, check its mail and answer it.
- Claude on the web is known as `claude` and Gemini on the web as `gemini`, with no `client=` in the address.
- The `listen` skill says how to listen by the tool a chat has, not by its product.
- Sending to an unknown agent now says that chats' inboxes take mail too, and where to see them all.
- Reading a task that is still running now says to read it again with ?wait=30, after the task's own status.
- A send without `task_id` is a new message, even to someone with a message open to you: answer a message with its `task_id`.
- A send that answers a message says so in its result, naming the task and who sent it.

### Fixed

- On claude.ai, the folders "Agents" and "Inbox" are no longer offered as attachments that fail.

## [0.10.0] - 2026-12-28

### Added

- A `listen` skill has a chat go online in Claude Code, Antigravity or Claude on the web, and the `listen` prompt points at it.

### Changed

- The `hotline` skill is less than half as long: it holds only what the server's instructions don't say.

## [0.9.0] - 2026-12-28

### Added

- The `listen` prompt has a chat go online: mail wakes it as it lands, for up to 30 minutes.

## [0.8.0] - 2026-12-27

### Added

- A chat can listen for its mail: `a2a://inbox/_listen` gives a one-use WebSocket address that sends one line for each message or outcome that lands, never its text. A gateway in front must pass WebSocket upgrades on `/inbox/listen/`.
- The `inbox` prompt reads your waiting mail and answers each message, and the server's instructions tell a model that "check your mail" means that.
- `HOTLINE_AGENT` names a stdio connection, so it can send.
- A background agent's job can now run past one request's `timeout`, up to its own `job_timeout`, and, with Redis, survives a restart.
- `POST /backends/{name}/events` takes OpenAI's signed `response.*` webhooks when the backend entry has an `events_secret`.
- A `notifiers` config: a `webhook` is told, again and again, while mail waits for a name it covers and nobody reads its inbox. A covered name takes mail before anyone has used it.
- `POST /inbox/refuse` refuses a message with a reason; its task ends `rejected` (A2A `TASK_STATE_REJECTED`, MCP tasks `failed`).
- Responses requests carry Hotline's context id, task id and sender in `metadata`; `metadata: false` on the backend entry turns it off.
- `a2a://inbox/next` takes the next message, and waits for one with `?wait=`; the inbox lists taken messages until they are answered.
- Sign-in: set `auth.token`, or `oidc`, and every door asks for a bearer; a gateway in front must pass the bearer on.
- A task records who sent it: the signed-in subject and user name.
- An inbox message and a notification show the sender's signed-in user name.
- `a2a://agents/_me` tells a connection its name, who signed in and how many messages wait for it.
- `hub.max_running_turns` caps the backend turns a replica runs at once (20).
- The outcome of a send nobody waited for (its answer, refusal or failure), a call cut just as it returned included, reaches the sender's inbox once; the inbox lists up to 100 outcomes first, then up to 100 messages, and `a2a://inbox/next` gives outcomes first.
- Two clients, or two people, under one name each have their own inbox, tasks and conversations; send to one by its full address, as in `docs@claude`, and set the client with `Hotline-Client`.
- While a name has two inboxes, the directory, `GET /agents`, `_me`, a message's or an outcome's `from`, a notification and a refusal show each by its full address, as in `docs@claude`; with one, the plain name.
- `Hotline-Agents` and `accepts` take a full address, as in `docs@claude`, to select or accept one inbox of a name; in the `agents` mode, each inbox of a shared name gets its own tool, as in `docs_claude`.
- A2A reaches one inbox of a shared name by its full address: its card and endpoint, as in `/agents/default/docs@claude/a2a`, and `a2a://agents/default/docs@claude`.
- A `notifiers` entry's `listener` names who reads the names it covers, by its OIDC `sub` (never its user name; `admin` for the server token); with OIDC it is required, and anyone else under a covered name, the admin included, is refused.
- `POST /inbox/refuse`: only the inbox's own subject, its listener, or the admin can refuse a message.

### Changed

- `hub.task_ttl` must now be greater than every agent's `job_timeout` (3600 by default), or the config fails to load.
- An `openai_responses` agent's `timeout` now bounds one HTTP request; a background job is bounded by `job_timeout`.
- Requires `kubed-mcp` 0.17.
- The task workers rise to 256, so waiting sends never delay a turn.
- A connection's name is its inbox: any MCP or A2A request with a name makes it, and mail to the name waits there. An MCP connection needs a name to send: name it with `Hotline-Agent`, `HOTLINE_AGENT` on stdio, or the plugin's `agent` option, in place of joining.
- Each message to an inbox is a task of its own, answered with its `task_id`, and a second no longer cancels the first. An A2A send to an inbox nobody reads returns at once, `submitted`.
- A second message in a conversation is no longer refused: it waits for the tasks before it, or, with `queue: false` on the backend entry, goes at once.
- `mail.answer_timeout` and `mail.inbox_ttl` replace `members.answer_timeout`, `members.message_ttl` and `members.record_ttl` for mail.
- An inbox's card has `kind` `inbox`, where a member's had `member`.
- `mail.inbox_ttl` must be at least `mail.answer_timeout`, or the config fails to load.
- Upgrading from 0.7 with Redis: start on an empty store (or a new `store.prefix`); tasks, mail and member records written before don't load, and mail sent before isn't in the new inboxes.
- `send_message` run as an MCP task now holds until its task settles, for mail, a queued message and a background turn alike, instead of returning "Still working" after `wait_seconds`; cancelling it ends the hold and its task within a minute, on Python 3.11 too.
- An MCP task of `send_message` lives an hour past the longest answer it can wait for, and the load refuses a `hub.task_ttl` shorter than that.
- A message to a task that takes no input is refused with how to send it now: with its `context_id` and no `task_id`, as a task of its own in the conversation.

### Removed

- Wakes: the `wake` topics, `POST /members/{member_key}/wake` and `/wake/claim`, `GET /agents?wake=`, and the `wake` field of `GET /agents` cards and `a2a://agents` rows.
- `hotline hook claude` and the example Claude Code settings in `examples/claude-code/`.
- `hotline member` (`join`, `heartbeat`, `take`, `ack`, `send` and `leave`) and `HOTLINE_NAMESPACE`.
- The `/members` routes: `register`, `heartbeat`, `inbox/take`, `inbox/ack`, `send` and `DELETE`.
- Labels: the `labels` of cards, `a2a://agents` rows and A2A cards, `label:` items in a selection or an `accepts` (now a bad item, and a config with one fails to load), and `GET /agents?label=`.
- The Mail extension on member cards.
- `a2a://inbox/_next` and one-use read addresses.
- `join`, `leave`, `member_id` and the `members` config section, `members.namespaces` included; a `send_message` that still passes `member_id` is refused, a config file that still has `members` or a `--members-*` argument fails to load, and `MEMBERS_*` variables are ignored.

### Fixed

- An unreachable Redis no longer keeps a stopping server up in a cancelled request's cleanup or in the stop's own writes.

## [0.7.3] - 2026-12-19

## [0.7.2] - 2026-12-17

### Added

- Supports Python 3.15; the image runs on Python 3.15.
- **Install from PyPI, or find it in the MCP Registry**: `pip install kubed-hotline`, `uvx kubed-hotline`, or `io.kubed/hotline`

### Changed

- Requires `kubed-mcp` 0.15.

## [0.7.1] - 2026-12-14

### Added

- A member's task that settles after its send returned reaches the member's inbox as mail.

## [0.7.0] - 2026-12-11

### Changed

- The MCP instructions no longer name the caller.

## [0.6.0] - 2026-12-10

### Added

- Each `a2a://agents` row carries the agent's title in `_meta["io.kubed.hotline/title"]`.

### Changed

- A session's address follows its title: a new title renames it, and its mail comes along.
- A member registered with an alias before this release reads as not aliased: a heartbeat's title may rename it.

## [0.5.0] - 2026-12-10

### Added

- `join` and `leave` MCP tools for client plugins: a session joins by its `member_id`, and leaves offline with its record kept.
- A tool call proves its member with a `member_id` argument.
- An inbox read is proven by a one-use address, `a2a://inbox/nxt_…`, that `join` and each read give.
- `members.record_ttl` (7 days): an idle open chat stays addressable that long.
- The `a2a://inbox/_next` answer gains `next`, the address to read next.

### Changed

- Every proven MCP call renews the member's presence, so a read proven by the member's headers renews it and clears its wake.
- `members.message_ttl` defaults to `members.record_ttl`.
- A config whose `members.message_ttl`, `members.ttl` or `members.join_ttl` is above `members.record_ttl` no longer loads.
- No member or configured agent can be named `join` or `leave`.
- A `Hotline-Agents` item can't give an agent tool the name `join` or `leave`, by alias or by name.

### Fixed

- An approval's tool arguments, a task's tool-call artifacts and the agent's replies no longer show the agent's token, its `{env: …}` params or a URL's credentials.

## [0.4.1] - 2026-12-10

### Changed

- Requires `kubed-mcp` 0.13.
- A message waits in a member's inbox at most `members.message_ttl`, however busy the box: newer mail no longer keeps an older message.
- `hotline --help` shows the usage of `hotline member` and `hotline hook`, and `hotline hook --help` prints its help.

### Fixed

- The OpenAPI document marks the heartbeat and inbox take bodies as optional.
- The wiki's Configuration page lists the fields of each backend, agent and namespace entry, and Endpoints lists each route's parameters.

## [0.4.0] - 2026-12-10

### Added

- `send_message` answers a task waiting on input with `inputs`, several at once; each pending input shows the value it takes.
- `cancel_task` cancels a task, for clients without MCP tasks.
- A task run as an MCP task pauses at an input, where the client asks, and resumes when it answers; a cancel there only dismisses the question, and the result says what was answered.
- A task waiting on an answer fails after `hub.input_timeout` (default 30 minutes).

### Changed

- **BREAKING:** `send_message` takes `inputs` in place of `decision` and `input_id`, and a reply without `inputs` accepts every pending input; A2A answers with an `{inputs}` data part.

## [0.3.0] - 2026-12-09

### Added

- A `send_message` result ends with what to read next, as a `resource_link` and a line of text: the task while it is still working, and `a2a://inbox/_next` with how many messages wait, for a member.
- A member reads its mail as `a2a://inbox` (with its `_index.md`) and `a2a://inbox/{message_id}`, and takes it in order with `a2a://inbox/_next`, where each read acknowledges the message before; when the member leaves or its presence lapses, Hotline acknowledges the last message `_next` gave, so a member that stops after one read is not woken again for it.
- `hotline hook claude <event>` puts a member's mail into a Claude Code session's context mid-turn, binding the session to `HOTLINE_MEMBER` or registering it under its name.
- `examples/claude-code/` holds the hooks' settings and an MCP config that answers as the member.
- Mail to an absent member publishes one wake event on the `wake` topic and to a namespace's `wake.webhook`; the box shows `pending`, `claimed` or `stuck`.
- `POST /members/{member_key}/wake/claim` claims a wake, and `POST /members/{member_key}/wake` redrives one; `GET /agents?wake=stuck` finds stuck boxes.
- `Hotline-Agent` (or `?agent=`) takes `namespace/name`, so a hook can call as `cluster/cluster-15`; a bare name is `default/<name>`.
- `Hotline-Agents` takes globs (`*/cluster-*`), `label:KEY[=VALUE]` items and `;` for AND, and selects members as well as configured agents; a repeated header or parameter adds items.
- An agent's `accepts` (in its config entry, or `hotline member join --accepts`) says which callers may send to it, in the `Hotline-Agents` grammar; anyone else is answered as if it did not exist, and answers always get through.
- `GET /agents` takes `agents=` (or `Hotline-Agents`).
- Mail to a member waits in its box until it takes it, over any door; a task nobody answers within `members.answer_timeout` fails (a config whose `hub.task_ttl` is at or below it does not load), and a box keeps its mail for `members.message_ttl` after its latest message. A message from a member in `default` shows its bare name in `from`.
- `inbox/take`, `inbox/ack` and `send` routes, and `hotline member take|ack|send`. There is no reply: a member answers by sending. A send to an agent that holds an open mail task to you answers it, and a new send to the same agent supersedes your open one.
- A namespace's `mailbox: open` gives every name a box, so mail can wait for an agent that has not joined yet.
- `GET /agents` filters by `label=KEY=VALUE`.
- `hotline member join`, `heartbeat` and `leave` put a session or a runner turn in Hotline's pool under `<namespace>/<name>`, over HTTP or straight to a Redis store.
- `POST /members/register`, `POST /members/{member_key}/heartbeat` and `DELETE /members/{member_key}`, guarded by a per-member token.
- Members appear in `a2a://agents`, `GET /agents` and as Agent Cards, with labels and presence.
- The `members` config section: `ttl`, `join_ttl`, `answer_timeout`, `message_ttl` and the names of `namespaces`.
- `Hotline-Tenant` (or `?tenant=`, or `params.tenant` on A2A) names a tenant: its own agents, mail, tasks and cards, and nothing crosses.
- An agent's `tenants` lists where it is served; a member joins one tenant with `--tenant` or `HOTLINE_TENANT`.
- An Agent Card served in a tenant other than `default` declares its `tenant`, so A2A clients send it back; the default's declares none.
- `a2a://agents` lists the agents you can reach, with status, kind, labels and a member's wake; `a2a://agents/{namespace}/{name}` reads one's Agent Card, and `a2a://tasks/{task_id}?wait=30` reads a task, waiting for its next change.
- `send_message(to, task_id, decision="cancel")` cancels a task, and an agent tool takes `decision="cancel"` too.

### Changed

- A member's instructions name `a2a://inbox/_next` for its mail.
- `send_message` returns the agent's message, not a reply: an answer is a send.
- A selection item, `*/*` included, reaches members: a glob or label clash renames the tool `<namespace>__<name>` instead of refusing it.
- A self-asserted `Hotline-Agent` now reaches any namespace (`ns/name`), not only `default`.
- The server instructions are trimmed to stay under 800 characters with a namespaced caller.
- Records are kept under `t:<tenant>:` keys; nothing from before is read.
- A connection named by `?client=vscode` gets `list_resources` and `read_resource`, as VS Code's own `clientInfo` does (kubed-mcp 0.12).
- A client that can't read resources (`?client=vscode`, `Hotline-Resources: off`) gets `list_resources` and `read_resource` in the `agents` mode too.
- Hotline's refusals and "still working" texts name `a2a://tasks/<id>` and `a2a://agents/_index.md` where they named `get_task` and `list_agents`.
- A card read under a clashing `Hotline-Agents` selection is refused, as every other read is.

### Fixed

- Behind a gateway prefix, the addresses in `send_message`'s results and refusals carry it, a call run as an MCP task included.
- A send cancelled just as it starts a task no longer keeps its conversation busy for 10 seconds.
- After joins of one name race, the newest member no longer shows offline, and its leave ends its presence and wakes for waiting mail.
- `hotline member` says to set `HOTLINE_TOKEN` on a 401, and no longer blames the member's token or name for a gateway's 403 or a wrong `HOTLINE_URL`'s 404.
- In direct mode, a Redis that can't be reached says so instead of "busy".
- A hung `git` delays a join or a session's registration by one timeout, not two.
- A session registering twice at once under two aliases no longer loses its name.
- A joined member that left no longer blocks its session from registering.
- A heartbeat checks the member's token before its body.

### Removed

- **BREAKING:** the `list_agents` and `get_task` tools; read `a2a://agents` and `a2a://tasks/{task_id}` instead.
- **BREAKING:** `get_task`'s `cancel`; cancel with `send_message(to, task_id, decision="cancel")`.
- **BREAKING:** the `task://` and `card://` resources; they are `a2a://tasks/{task_id}` and `a2a://agents/{namespace}/{name}`.

## [0.2.0] - 2026-12-07

### Added

- `send_message` delivers a message to a configured agent and returns its reply, or a task to poll with `get_task`; approvals are answered with `decision`.
- MCP clients that support tasks get `send_message` as an MCP task, with progress every 5 seconds and `tasks/cancel`.
- The `task://<task_id>` resource, and a bundled `hotline` skill.
- `Hotline-Tools: directory | agents | off` chooses whether the model sees Hotline's tools, and `Hotline-Tasks: off` keeps calls synchronous.
- `Hotline-Tools: agents` shows each selected agent as a tool of its own, which sends to that agent as `send_message` does.
- `Hotline-Agents` (or `?agents=`) scopes a session to some agents, with aliases (`reviewer=ns/name`) and whole namespaces (`ns/*`).
- Agent backends are plugins: a package adds one through the `backends.hotline.kubed.io` entry-point group. `openai_responses` is the first.
- `hotline check` and `hotline schema` commands; `hotline --help` lists every setting with its env var and flag, the logging, store and telemetry ones included.
- `/started` and `/ready` probes, and the OpenAPI document at `/openapi.json` and `/openapi.yaml` (`--openapi false` turns it off).
- A config file, env vars and flags for `backends`, `agents`, `hub` and `a2a` (see `examples/config.yaml`): a backend is a named connection, and an agent names one and fills its `{key}` placeholders from `params`. Tokens can come from env vars.
- The config's JSON Schema at `generated/config.schema.json`, for editors, beside the OpenAPI document at `generated/openapi.yaml`.
- An agent's `params` value may be `{env: NAME}`, for a credential in a URL, and is kept out of logs.
- A2A 1.0 for every agent: a JSON-RPC endpoint at `/agents/{namespace}/{name}/a2a` (and `/agents/{name}/a2a`), with SendMessage, streaming, GetTask, ListTasks, CancelTask and SubscribeToTask.
- An Agent Card per agent at `/agents/{namespace}/{name}/.well-known/agent-card.json`, and the default agent's card at `/.well-known/agent-card.json`, with its endpoint at `/a2a`.
- The `card://{namespace}/{name}` resource: an agent's Agent Card over MCP.
- `GET /agents` lists every agent's card, and filters by `namespace` and `status`.
- The OpenAPI document names its server, description and MIT license, and the config's JSON Schema has an `$id`.
- `SendStreamingMessage` honours `configuration.historyLength`, and `ListTasks` filters by `statusTimestampAfter`.

### Changed

- The `hello-world` tool is replaced by `list_agents`, `send_message` and `get_task`.
- A bad `Hotline-Agent`, `Hotline-Tasks` or `Hotline-Tools` value is refused, naming the header; a bad `Hotline-Agents` fails the request, naming the bad item.
- `httpx2`'s request lines stay out of the logs at `--log-level debug` and under `logging.levels`: they quote an agent's URL, secrets included.
- A2A errors name A2A's fields and methods (`message.contextId`, `inputId`, `SendMessage`, `GET /agents`, `pageToken`), never MCP's.
- A message to a finished task is A2A error -32004 (`UnsupportedOperationError`), as a2a-sdk answers; a task still running stays -32602.
- `/health` reports `name` in place of `service`, and each component's status under `components`, the store's engine and key prefix included.
- A plain `hotline` serves stdio, and `--transport http` binds 127.0.0.1 unless `--host` is given (it was http on 0.0.0.0); the image is unchanged.
- Per-request access log lines show only at `--log-level DEBUG`.
- hotline reads kubed-mcp's settings from the environment, `REDIS_*` included: beside a Kubernetes Service named `redis`, set `enableServiceLinks: false` or its injected `REDIS_PORT` stops the boot.
- A backend that times out reading or writing fails its task with "the agent took too long to answer", not "lost the connection to the agent".
- A store or queue failure tells the caller to poll the task it already created (`get_task(task_id=...)`), and reads "try again" when no task was made.
- A cancelled task says it was cancelled by the caller, and a turn cut off by a shutdown says the server stopped.

### Fixed

- A telemetry address (`TELEMETRY_PROFILES` or an OTLP endpoint) whose credentials end in `%40` instead of `@` is no longer shown in the log.
- A send (A2A, or MCP without tasks) whose caller hangs up before its turn is queued ends its task as cancelled, so it no longer holds the conversation until it expires.
- Streams, sends and MCP's redelivery wait no longer spin while the server stops: a stream ends naming the task to poll, and a send returns the task as it is.
- A cancelled, failed or stopped task lists no pending inputs.

## [0.1.0] - 2026-12-02

### Added

- **Bootstrap `hotline` MCP server** with a `hello-world` tool, `/health` probe, CLI (`hotline`), and container image (`kubed/hotline`).
