# Agent Tools Implementation Plan

> **History.** Built the `Hotline-Agents` selection and one tool per agent in the `agents` mode.
> SHIPPED in PR #37 (Epic 1, kubed-io/hotline#2, its #33). Its requirements are MCP-23 to MCP-27 in
> the wiki spec. A `reply` field of the task view is `message` (MCP-11, DOM-10), and a "peer" is a
> member. The directory mode lists four tools, not three (MBR-7). **Do not execute: this plan is
> history.**

**Goal:** Scope an MCP session to some agents with `Hotline-Agents`, and show each selected agent as a tool of its own in the `agents` mode, each one `send_message` with `to` bound (#33, MCP-23 to MCP-27).

**Architecture:**
- The rules live in `domain` (parsing the selection) and in `Directory` (matching, naming, collisions). The front door holds none.
- The selection rides on `Caller`. The hub and the tools pass it to the directory. On a worker it arrives through the carry.
- Agent tools are never registered. `HotlineVisibility` copies `send_message`'s `Tool` per selected agent on `tools/list`. On `tools/call` it rewrites an agent tool's call into `send_message` with `to` set, before the tasks extension.

**Tech Stack:**
- Python ≥ 3.11 and pydantic 2.
- `kubed-mcp[tasks,store]>=0.10.0,<0.11`, FastMCP and fastmcp-tasks through `kubed.mcp`. Tests may use `fastmcp.Client`, `fastmcp.client.transports` and `fastmcp_tasks.client` directly.
- pytest with pytest-asyncio (`asyncio_mode = "auto"`), on the memory engine, plus Redis in CI (the `engine` fixture).

**Spec:** this plan's Design section, plus the wiki rows pinned by this branch's `wiki` submodule. That is `wiki/superpowers/specs/mcp-surface.md`: MCP-1, MCP-3, MCP-4, MCP-11, MCP-20, and MCP-23 to MCP-28.

#33's notes are the approved draft spec. #2 ruled on them on 2026-12-04 at 21:32 UTC, and Dr K approved them after #6 merged (#34, `issue-2` at `e6dc324`). No draft spec file is on this branch, and this plan does not write a separate one. The Design below is those notes, checked against the merged code. What this plan adds to them is marked **Found** (read in the code) or **Decided** (a choice the spec left open).

---

## Design

### Scope

- **In:**
  - MCP-23 and MCP-24 (the selection), and MCP-25 to MCP-27 (agent tools).
  - The `agents` parts of MCP-1, MCP-3, MCP-4, MCP-11 and MCP-20.
  - Replacing #6's two `NotImplementedError("MCP-4, MCP-25: kubed-io/hotline#33")` blanks, in `mcp/visibility.py` and `mcp/instructions.py`.
- **Out:**
  - **MCP-28 moves to Epic 2 (#9), "with members"** (ruling 1). Hotline sends no `notifications/tools/list_changed`, and a test holds that. **Ruling (Task 1, finding 4):** FastMCP declares `tools.listChanged: true` itself, on both eras, and kubed-mcp has no public switch, so Hotline can't withhold the declaration. Dr K (2026-12-05 02:43): no kubed-mcp switch; MCP-28 makes the declaration true in Epic 2, and a client that never gets a notification keeps its listing.
    - Exception: Task 1 finds that kubed-mcp 0.10 reloads config. Then the notification fires on reload, and Task 1 adds a task for it before Task 2.
  - `agent://` (#7), `check_inbox` and boxes (MAIL-4, Epic 2), and push.
  - #2's loose ends (retry wording, `get_task` for legacy clients and the rest) are #2's sub-issue. Item 7 of that list touches `visibility.py`, and re-reads it after this merges.

### Rulings this plan carries (#2, 2026-12-04)

1. **MCP-28 is Epic 2's.** See Scope.
2. **In Epic 1, the selection matches the directory's configured agents only**, whatever their `enabled` flag. Boxes join through the directory in Epic 2, with no change to the selection code.

### The selection (MCP-23), in `domain/selection.py`

- **`SelectionItem`** is a frozen pydantic model with these fields:
  - `position: int`, 1-based, among the header's non-empty items;
  - `text: str`, the item as written, stripped;
  - `alias: str | None`;
  - `selector: str`, the part after `=`: `name`, `namespace/name` or `namespace/*`, as written.
- **`Selection`** is a frozen pydantic model with `items: tuple[SelectionItem, ...] | None`, where None means every agent.
  - `EVERY = Selection(items=None)` is a module constant.
  - `Selection.parse(value: str | None) -> Selection`.
- **Found:** `domain` is pure and imports neither `config` nor `kubed.mcp`, and `config.address()` lives in `config`. So the domain only checks the grammar, with one regular expression, and keeps the selector as written. The directory splits it with `config.address()`, which also splits `ns/*` into `("ns", "*")`. No second splitter is written.
- **The grammar.**
  - A value is split on `,`, and each item is stripped.
  - **Decided:** empty items are skipped, so `a, b,` is two items. A value with no item left is refused: `Hotline-Agents names no agent.`
  - An item is `[<alias>=]<selector>`:
    - `<alias>` is a slug (`backends.base.SLUG`);
    - `<selector>` is `<name>` (in `default`), `<namespace>/<name>`, or `<namespace>/*`;
    - each `<namespace>` and `<name>` is a slug. The slug fragment is defined in `selection.py`, and a test holds that `^<fragment>$` equals `backends.base.SLUG`.
- **Parse refusals.** Each is `InvalidSelection`, a new `InvalidRequest` subclass in `domain/errors.py`, exported from `domain`.
  - **Decided:** an item is named by its position, and is quoted only when it matches `[A-Za-z0-9_./*=-]{1,200}`. That keeps a control character or a huge value out of the text, as MCP-1 does for `Hotline-Agent`. `named(item)` gives `item 2 'X=a'`, or `item 2` when the item isn't quoted.
  - `f"Hotline-Agents {named} must be [alias=]name, [alias=]namespace/name or namespace/*."`
  - `f"Hotline-Agents {named} can't give an alias to namespace/*."`

### Matching and naming (MCP-23, MCP-24, MCP-25), in `hub/directory.py`

- **`AgentTool`** goes in `domain/selection.py`. It is a frozen pydantic model, `AgentTool(tool: str, card: AgentCard)`.
- **`Directory.select(scope: Selection) -> list[AgentTool]`.** It is async (Epic 2 adds peers), and in config order.
  1. **Matching.** Every configured agent, of any status, that `scope` selects. An item matches an agent when `address(item.selector)` is the agent's `(namespace, name)`, or is `(namespace, "*")`. `EVERY` matches every agent. An item that matches nothing adds nothing.
  2. **An agent's alias** is the alias that any matching item gives it.
     - **Decided:** an agent has one tool. When two items give one agent two different aliases, the later one is refused: `f"Hotline-Agents {named} names '{address}' again as '{alias}'; it is '{other}' already."`
     - An unaliased item that also matches an aliased agent changes nothing: `r=ns/a, ns/*` lists `r` and the rest of `ns` by name.
  3. **Tool names.**
     - An aliased agent's tool is its alias.
     - An unaliased agent's tool is its `name`. When two or more unaliased agents share a name, each is `f"{namespace}__{name}"`.
     - A `namespace__name` over 64 characters is left out, and logged at WARNING: `"agent %s shares its name with another selected agent, and %s is over 64 characters: give it an alias in Hotline-Agents"`, with the agent's `display` and the tool name.
  4. **An alias that equals another selected agent's tool name** is refused, naming the later item of the two: `f"Hotline-Agents {named} gives the tool name '{tool}', which {other_named} gives too."` For an agent named by a `ns/*` item, `other_named` is that item.
- **The unknown-agent text (MCP-24).** `Directory.unknown(agent: str, scope: Selection) -> UnknownAgent` is the one place that writes it.
  - With `EVERY`, the text is MCP-9's, unchanged: `Unknown agent '{shown}'. Available agents: {online, or none}. Call list_agents to inspect.`
  - With a selection: `Unknown agent '{shown}'. Available agents in this session's Hotline-Agents selection: {online selected, or none}. Call list_agents to inspect.` It names the header and never quotes it.
- **Scoped reads.** Each takes `scope: Selection = EVERY`, so A2A and the HTTP roster are unchanged:
  - `cards(*, status, kind, scope)` keeps only the selected agents;
  - `card(agent, *, scope)` treats an agent outside `scope` as unknown (`unknown(agent, scope)`);
  - `require(agent, *, scope)` is the same, then MCP-9's offline check.

### The caller and the worker (MCP-1, MCP-16)

- `Caller` gains `agents: Selection = EVERY`. `AGENTS = ("hotline-agents", "agents")`. `caller_of` reads it with the same header-beats-query rule, and parses it with `Selection.parse`.
- **Found:** on a worker, `request_values()` gives `({}, <snapshotted headers>)`, so the query is lost (#6's Task 1 findings). kagent's URL `…/mcp?tools=agents&agents=agy-ide&agent=foo` would lose its mode and selection on path A.
- **Decided:** the carry keeps them. `carried(request)` adds:
  - `CARRIED_AGENTS = "hotline-carried-agents"`, the selection's raw value (header or query, `None` when absent);
  - `CARRIED_TOOLS = "hotline-carried-tools"`, the mode.

  On a worker, `caller_of()` reads `tools` and `agents` from these, as it does the agent. A live request ignores them.
- `carried` validates the selection's grammar (it calls `caller_of(request)`). A bad header has been refused by `HotlineVisibility` before the carry runs.

### The hub and the tools (MCP-24, MCP-11)

- `Hub.accept(caller, request, *, task_id=None, scope: Selection = EVERY)` calls `directory.require(request.to, scope=scope)`. `Hub.send(..., scope=EVERY)` passes it on. An answer is scoped too, because `accept` requires the agent first.
- `deliver(hub, caller, ctx, request, *, wait_seconds, via)` passes `scope=caller.agents` to `accept` and to `send`. Its signature doesn't change.
- `list_agents` reads `caller_of()` in its body and calls `cards(..., scope=caller.agents)`. It doesn't take `Inject[Caller]`: the tool's input schema must not change.
- **`via` (MCP-11)** is re-derived and never stored: `await via_of(hub, caller, to)` in `mcp/tools.py`.
  - In the `agents` mode, when `to` is a selected agent with a tool, it is that tool's name.
  - Otherwise it is `send_message`.
  - **Decided:** a `send_message` call made by name in the `agents` mode is told to answer with the agent's tool. That is the tool the model sees. The worker can't tell the two apart, because the call is rewritten before the carry.

### Agent tools (MCP-25 to MCP-27), in `mcp/agent_tools.py`

- **`agent_tool(send: Any, selected: AgentTool) -> Any`** takes `send_message`'s registered `Tool` and returns `send.model_copy(update=...)` with:
  - `name=selected.tool`;
  - `title=card.title`;
  - `description=describe(card)`;
  - `parameters`: `send.parameters` deep-copied, with `to` removed from `properties` and from `required`.

  Annotations, the output schema and the task setting are `send_message`'s (MCP-26). No FastMCP name is imported: the `Tool` comes from `call_next`.
- **`describe(card: AgentCard) -> str`** joins, with `"\n"`:
  - `card.description`;
  - `"Skills: " + ", ".join(skill names) + "."`, only when the card's skills are configured. **Decided:** the directory's default skill (`id == "default"`) doesn't count;
  - `f"Sends a message to {display} through Hotline; pass context_id to continue a conversation."`

  When the text passes 1024 characters, the description is cut first, ending `…`, so the last two lines survive. If they alone pass 1024, the whole text is cut to 1023 characters plus `…`.
- **`HotlineVisibility(directory: Callable[[], Awaitable[Directory]])`.** `McpComponent` builds it as `HotlineVisibility(lambda: mcp.resolve(Directory))`, the same closure pattern as `Turns`.
- **`on_list_tools`:**
  - With no request: unchanged, the three registered tools.
  - It calls `select(caller.agents)` in every mode, so a bad selection fails a listing the same way in every mode.
  - `directory` and `off` are `LISTINGS`, as now. The `agents` key and `_agents` are deleted.
  - In `agents` mode: one `agent_tool(send, s)` per selected agent, then `get_task` unless `tasks_client`.
- **`on_call_tool` (the `_rewrite` step):**
  - `_rewrite` becomes `async def _rewrite(context, caller, directory) -> context`. It runs where #6's runs, before the MCP-5 strip.
  - A name the server registers is left alone.
  - Any other name is looked up in `select(caller.agents)`, in every mode: a mode changes what the model sees, never what can be called (MCP-4).
    - The lookup runs under `refusals()`, so `UnknownAgent` is a tool error with MCP-9's text.
    - When an agent tool is found, the call becomes `send_message` with `arguments={**args, "to": canonical(address)}`.
    - **Decided:** an agent-tool call that passes `to` is refused, never re-targeted: `ToolError(f"{name} sends only to its own agent; it takes no 'to'.")`.
    - When no agent tool is found: in the `agents` mode, `directory.unknown(name, caller.agents)` (MCP-27's stale name); in the other modes, `call_next`, which gives FastMCP's unknown-tool error.
  - How the call is rewritten (`context.copy(message=…)`, or what Task 1 finds) is Task 1's.
- **Selection refusals reach the client as invalid params** (MCP-23): `MCPError(INVALID_PARAMS, text)` from `on_list_tools`, `on_call_tool` and `on_read_resource`. A bad `Hotline-Agent`, `Hotline-Tasks` or `Hotline-Tools` keeps #6's mapping.

### Instructions (MCP-20)

`INSTRUCTIONS["agents"]` names the caller, in under 800 characters. **Ruling (Task 1, finding 5):** `instructions` is sync-only, so it names no tool; Dr K approved this fallback on 2026-12-05.

```
Hotline lets you message other agents. You are '{agent}'.
Each tool except get_task sends to one agent.
- context_id: pass the one a reply returned to continue that conversation; omit it to start a new one.
- Approvals: a task in input_required waits on you. Answer it with the same tool, passing task_id and decision='approve' or 'reject'.
- get_task: a reply still working comes back with its task_id. Poll it with get_task(task_id, wait_seconds=...); never send the message again.
The full guide: skill://hotline/hotline/SKILL.md
```

- The text is the same whatever the selection, an empty one included: the tool list itself shows what is selected.
- A bad selection gives None, as a bad header does now.
- The tool names and a no-agent line were dropped: they need `Directory.select`, which is async, and a sync `instructions` can't await it (finding 5). An async `on_initialize` middleware could hand the names over through a `ContextVar`; nothing pins that, so it is not taken (Dr K, 2026-12-05 02:43: keep the fallback until kubed-mcp ships an async callback).

### Wiring and generated files

- `McpComponent` passes the `Directory` closure to `HotlineVisibility` only: `instructions` stays sync (finding 5). No component, section or route is added.
- `generated/` and `wiki/Tools.md` are expected unchanged: no registered tool changes. Both `--check`s say so.

### Task 1 findings

Probed on kubed-mcp 0.10.0, FastMCP and fastmcp-tasks 4.2.7. Each finding has a pin in `tests/test_upstream_pins.py`. Lines marked *(observed)* were seen at runtime or in the source, and are not pinned. Findings 1 and 2 hold, so the plan goes on. Finding 4 adds a conflict with ruling 1 (below), and finding 5 takes the fallback.

1. **`on_call_tool` can replace the call's name and arguments.** FastMCP looks the tool up after the whole chain: its `call_next` calls `self.call_tool(context.message.name, context.message.arguments, run_middleware=False)` (`fastmcp/server/server.py` 1718–1725). The tasks extension's interceptor sits between the chain and that lookup. It is handed `context.message`, and looks up `params.name` (`fastmcp/server/extensions.py`, `wrap_tool_call_interceptor`; `fastmcp_tasks/extension.py`, `intercept_tool_call`). So a renamed call is the registered tool's, its `TaskConfig` included, and a tasks client gets a task of it.
   - **Call shape for Task 6's `_rewrite`:**
     ```python
     message = context.message
     # address: the found agent tool's, as Design says
     arguments = {**(message.arguments or {}), "to": canonical(address)}
     context = context.copy(
         message=message.model_copy(update={"name": "send_message", "arguments": arguments})
     )
     return await call_next(context)
     ```
     `MiddlewareContext` is a frozen dataclass and `copy(**kw)` is `dataclasses.replace`. The message is a pydantic `CallToolRequestParams`, so `model_copy` keeps its `_meta` (the version spec).
   - *(observed)* A middleware ahead of `HotlineVisibility` sees the agent tool's name. That includes kubed-mcp's call metrics, so a call is recorded under the agent tool's name. `_Carry`, after it, sees `send_message`.
   - *(observed)* Nothing checks a call's arguments against the listed schema before the chain. A call of an agent tool that passes `to` reaches `on_call_tool` with `to` in it, so Task 6's refusal is reachable.
   - *(observed)* An unknown name passed to `call_next` is FastMCP's tool error `Unknown tool: '<name>'`. A `ToolError` raised in `on_call_tool` is a tool error too (`_on_call_tool` returns every `FastMCPError` as an `isError` result).
   - Pinned by `test_a_middleware_can_rename_a_call_before_the_tasks_extension`: a tasks client's call of `alias` gives a task that runs `target` with `to` bound, and a legacy client's runs it in the foreground.
2. **`on_list_tools` may return copies of a registered `Tool`.** Nothing after the middleware looks a listed tool up by name: `_on_list_tools` dedupes by name, calls `tool.to_mcp_tool()` and paginates (`fastmcp/server/mixins/mcp_operations.py` 123–197). A copy keeps `send_message`'s annotations, output schema and `task_config`. So a legacy-era listing shows its `execution.taskSupport` (`to_mcp_tool` writes it from `task_config`, `fastmcp/tools/base.py` 408–413), and a 2026-07-28 listing shows none, as #6 found.
   - **Call shape for Task 6's `agent_tool`:**
     ```python
     parameters = copy.deepcopy(send.parameters)
     parameters["properties"].pop("to", None)
     parameters["required"] = [p for p in parameters.get("required", []) if p != "to"]
     return send.model_copy(
         update={"name": tool, "title": card.title, "description": describe(card), "parameters": parameters}
     )
     ```
     `model_copy` is shallow: without the deep copy, the registered `send_message` loses `to`. The `title` field beats `annotations.title` in `to_mcp_tool`.
   - *(observed)* FastMCP caches each listed tool's input schema by name for `Mcp-Param` header checks only (`_wire_input_schemas`). An agent tool's copy goes in it, and does no harm.
   - Pinned by `test_a_listing_may_hold_copies_of_a_registered_tool`.
3. **On a worker, `request_values()` is `({}, <snapshotted headers>)`.** The query is lost. The snapshot is `get_http_headers(include_all=True)` (`fastmcp_tasks/context.py` 205), so every header the client sent is in it: `hotline-agents` and `hotline-tools` reach the worker. What `carry` writes reaches it too, and `carry` runs on the live request, so it can read the query (`request.query_params`).
   - So Task 3's `carried` resolves the selection and the mode header-beats-query on the live request, and writes `hotline-carried-agents` and `hotline-carried-tools`. On a worker, `caller_of()` reads those, as it reads the agent.
   - *(observed)* The snapshot is a dict, so a repeated header comes back as one value.
   - Pinned by `test_a_worker_has_no_query_but_keeps_carried_headers`. It sends `Hotline-Tools: off`, not `agents`: Hotline's `agents` listing is still the #33 blank until Task 6. `_call_over_http` now takes `url` and `headers`, for Task 3's and Task 6's path A tests.
4. **kubed-mcp 0.10 never reloads config.** `QuickMCP.config` is "the config loaded at construction: read-only, and never reloaded" (`kubed/mcp/app.py` 639–642). It has no setter, it is the same object while serving, and no public name reloads it. kubed-mcp handles only SIGTERM. `serve(staging)` and `generation` swap plugin sets (PLUG-51), not config. So ruling 1's exception doesn't apply: no task is added, and Task 8 records MCP-28's move. Pinned by `test_the_config_is_never_reloaded`.
   - **Also found, against ruling 1:** FastMCP declares `tools.listChanged: true` on both eras, whatever the server sends. A legacy era reads it from FastMCP's default `NotificationOptions(tools_changed=True)` (`fastmcp/server/low_level.py` 505–509). A 2026-07-28 era derives it from the `subscriptions/listen` handler (`mcp/server/lowlevel/server.py` 596–601). kubed-mcp offers no public way to turn it off. Pinned by `test_fastmcp_declares_tools_list_changed`.
   - So Task 6's `test_no_list_changed_capability` can't pass as written. What holds is that Hotline sends no `notifications/tools/list_changed`: nothing in Hotline or kubed-mcp calls `notify_tools_changed`. **Ruling:** Task 6's test becomes `test_no_list_changed_is_sent`, and a switch is asked of kubed-mcp through #2 (see Scope).
5. **`mcp.instructions(fn)` is sync-only.** `_Describe` calls `fn(resolved)` and never awaits it (`kubed/mcp/_handshake.py`, `_written`). The type is `Instructions = Callable[[Resolved], str | None]`. An async `fn` gives a coroutine: kubed-mcp logs `instructions gave coroutine, not a string` at error, and the built instructions stay.
   - A sync `fn` runs inside the `initialize` or `server/discover` request. It reaches `caller_of()` (that request's headers and query over HTTP), the `Resolved`, and `mcp.config`. It can't reach `Directory.select`, which is async.
   - **Fallback, taken:** the `agents` instructions' second line is `Each tool except get_task sends to one agent.`, with no names. `instructions` stays sync, and `McpComponent` gives it no `Directory`. `{tools}` is struck from Task 7. The no-agent line goes with it: it needs `select` too, so the line is the same whatever the selection.
   - *(observed, not taken)* A middleware's `on_initialize` and `on_discover` are async, and run inside `_Describe`. One that awaits `select` before `call_next`, and sets a `ContextVar` the sync `fn` reads, gave the names on both eras in a probe. It uses only public hooks. It is #2's call whether to put the names back that way.
   - Pinned by `test_instructions_are_called_sync`.
6. **`MCPError(INVALID_PARAMS, text)` raised in `on_call_tool` reaches the client as a JSON-RPC error**, code -32602, with the text as written. `_on_call_tool` catches only `NotFoundError`, `DisabledError` and `FastMCPError`, and `MCPError` is none of them. The same holds from `on_list_tools`, and #6 found it for a resource.
   - **Call shape:** `raise MCPError(INVALID_PARAMS, str(refusal)) from None`, with `from kubed.mcp.protocol import INVALID_PARAMS, MCPError`. In `on_call_tool` it has to be raised outside `refusals()`, which turns a refusal into a tool error. Today's `_mcp_refusals` uses `INVALID_REQUEST`; Task 6 gives a selection refusal `INVALID_PARAMS`.
   - Pinned by `test_an_mcp_error_from_on_call_tool_reaches_the_client`, for a call and a listing.

## Global Constraints

- Python 3.11 floor, with no 3.12+ syntax. FastMCP is reached only through `kubed.mcp`, and production code imports no private FastMCP name (AGENTS.md rule 2). If a probe needs one, stop and report to #2.
- An address is split only by `config.address()`, and shown only by `display()`. Records and keys hold `<namespace>/<name>`.
- No refusal quotes a header value, except a selection item that passes the quoting rule above.
- Front doors hold no rules: matching, naming and the unknown-agent text are `Directory`'s.
- `deliver()` stays the only body of a sending tool. No turn-level retry, and the hub replaces `pending_inputs`.
- `TasksComponent` stays last in `main.components()`.
- After this PR, `grep -rn NotImplementedError kubed/` shows only #7's blanks.
- `ruff check .`, `pytest`, `python scripts/generate_wiki.py --check` and `python -m kubed.mcp.generate kubed.hotline.main:create_app --check` pass at the end of every task. The last two are expected unchanged throughout.

## Review Focus

1. **A selection header with junk:** a control character, 10 000 characters, or `A=B` in uppercase. It is refused naming the item's position, and never echoes it (Task 2: `test_an_unsafe_item_is_named_by_position_only`).
2. **An agent-tool call that passes `to`.** It is refused and never sent to the other agent (Task 6: `test_an_agent_tool_takes_no_to`).
3. **The kagent URL on path A:** `?tools=agents&agents=x&agent=foo`, a tasked call of the agent tool. The worker keeps the mode and the selection, and `status_message` names the agent tool (Task 6: `test_the_query_form_survives_path_a`).
4. **Overlapping items:** `r=ns/a, ns/*`, and `r=a, s=a`. The first lists `r` and the rest of `ns`; the second is refused at item 2 (Task 4: `test_an_alias_beats_a_wildcard`, `test_two_aliases_for_one_agent_are_refused`).
5. **A selection that matches nothing.** The `agents` mode lists only `get_task` (nothing for a tasks client), and `send_message` gives the unknown-agent text ending `none` (Task 4: `test_an_empty_match_selects_nothing`). ~~The instructions say no agent is selected~~: struck by finding 5; they read the same for any selection (Task 7: `test_agents_instructions_name_no_tool`).

---

### Task 1: Probe kubed-mcp 0.10, and record the findings

**Files:**
- Modify: `tests/test_upstream_pins.py`, and this plan's "Task 1 findings"

**Interfaces:**
- Produces: the findings, with one pin per finding. Later tasks take their names from them.

- [ ] **Step 1: Read the installed sources:** FastMCP's middleware context and `call_tool` path, its `list_tools`, fastmcp-tasks' interceptor, and kubed-mcp 0.10's `instructions`, `request.py` and config loading. Answer:
  1. Can `on_call_tool` replace the call's name and arguments, and is the tool looked up after the chain? Does the tasks extension then treat the call as `send_message`'s, and create a task for a tasks client?
  2. May `on_list_tools` return `model_copy`s of a registered `Tool` with a new name, title, description and `parameters`? Does a legacy-era listing keep `execution.taskSupport` on the copy?
  3. On a worker, does `request_values()` hold the client's `hotline-agents` and `hotline-tools` headers, and is the query `{}`? Does a value `carry` writes reach it?
  4. Does kubed-mcp 0.10 reload config while serving (ruling 1's exception)?
  5. Does `mcp.instructions(...)` take an async callable? If not, what can a sync one reach?
  6. Does `MCPError(INVALID_PARAMS, text)` raised in `on_call_tool` reach the client as a JSON-RPC error, code -32602, with the text as written?
- [ ] **Step 2: Write one pin per answer** in `tests/test_upstream_pins.py`, each on `create_app` with a throwaway tool or middleware. For example:
  - `test_a_middleware_can_rename_a_call_before_the_tasks_extension`;
  - `test_a_listing_may_hold_copies_of_a_registered_tool`;
  - `test_a_worker_has_no_query_but_keeps_carried_headers`;
  - `test_instructions_may_be_async`, or `test_instructions_are_called_sync`;
  - `test_an_mcp_error_from_on_call_tool_reaches_the_client`.
- [ ] **Step 3: Run them.** `pytest tests/test_upstream_pins.py -v`. Expected: PASS. A pin that can't pass is a finding: record what is true instead.
- [ ] **Step 4: Fill in "Task 1 findings".**
  - If 1 or 2 fails, stop and report to #2 before Task 2. A `Provider` subclass, or a kubed-mcp change, is #2's call. Use no private FastMCP import.
  - If 4 finds a reload, add a task after Task 6 that declares `tools.listChanged` and sends it on reload. Otherwise Task 8 records MCP-28's move.
  - If 5 is sync-only, record the fallback: the `agents` instructions say `Each tool except get_task sends to one agent.`, with no names. Then strike `{tools}` from Task 7.
- [ ] **Step 5: Checks.** `ruff check .` and `pytest`.
- [ ] **Step 6: Commit.** `test: pin what agent tools need from kubed-mcp 0.10`

### Task 2: The selection model (MCP-23's grammar)

**Files:**
- Create: `kubed/hotline/domain/selection.py`
- Modify: `kubed/hotline/domain/errors.py` (`InvalidSelection`), `domain/__init__.py` (exports)
- Test: `tests/test_selection.py`

**Interfaces:**
- Produces:
  - `SelectionItem(position: int, text: str, alias: str | None, selector: str)`, with `named() -> str`;
  - `Selection(items: tuple[SelectionItem, ...] | None)`, with `parse(value: str | None) -> Selection` (a classmethod);
  - `EVERY: Selection`;
  - `AgentTool(tool: str, card: AgentCard)`;
  - `InvalidSelection(InvalidRequest)`.

- [ ] **Step 1: Write the failing tests:**
  - `test_no_value_is_every_agent`: `Selection.parse(None) == EVERY`, and `EVERY.items is None`.
  - `test_items_parse`: `"reviewer=selenium-flow/code-245, bar ,ns/*"` gives three items, as `(position, alias, selector)`: `(1, "reviewer", "selenium-flow/code-245")`, `(2, None, "bar")` and `(3, None, "ns/*")`.
  - `test_empty_items_are_skipped`: `"a,,b,"` gives two items, at positions 1 and 2.
  - `test_no_item_is_refused`: `" , "` raises `InvalidSelection("Hotline-Agents names no agent.")`.
  - `test_a_bad_item_is_refused_naming_it`: parametrised over `"Bad"`, `"a/b/c"`, `"=a"`, `"a="`, `"*"` and `"a=b=c"`. Item 2 of `"ok," + bad` gives `f"Hotline-Agents item 2 '{bad}' must be [alias=]name, [alias=]namespace/name or namespace/*."`.
  - `test_an_alias_on_a_wildcard_is_refused`: `"r=ns/*"` gives `"Hotline-Agents item 1 'r=ns/*' can't give an alias to namespace/*."`
  - `test_an_unsafe_item_is_named_by_position_only` (Review Focus 1): `"a\x07"`, `"a b"` and `"a" * 10_000` each give `"Hotline-Agents item 1 must be …"`, without the value.
  - `test_the_slug_is_the_backends`: `f"^{selection.SLUG_PART}$" == backends.base.SLUG`.
  - `test_the_selector_splits_with_address`: `config.address("ns/*") == ("ns", "*")` and `config.address("a") == ("default", "a")`. Task 4's matching relies on this.
- [ ] **Step 2: Run them.** `pytest tests/test_selection.py -v`. Expected: FAIL (no module).
- [ ] **Step 3: Implement per Design** ("The selection"): one compiled pattern, `^(?:(?P<alias>SLUG)=)?(?P<selector>(?:SLUG/)?SLUG|SLUG/\*)$`, built from `SLUG_PART`. `domain/selection.py` imports nothing outside `domain` and pydantic.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Checks.** `ruff check .` and `pytest`.
- [ ] **Step 6: Commit.** `feat: parse the Hotline-Agents selection (MCP-23)`

### Task 3: The caller's selection, carried to the worker

**Files:**
- Modify: `kubed/hotline/caller.py`
- Test: `tests/test_caller.py`

**Interfaces:**
- Consumes: Task 2's `Selection`, `EVERY` and `InvalidSelection`.
- Produces: `Caller.agents: Selection`; `AGENTS = ("hotline-agents", "agents")`; `CARRIED_AGENTS = "hotline-carried-agents"`; `CARRIED_TOOLS = "hotline-carried-tools"`; `carried()` writes both.

- [ ] **Step 1: Write the failing tests:**
  - `test_the_selection_header_beats_the_query`: `Hotline-Agents: a` with `?agents=b` selects `a` only.
  - `test_the_query_form`: `?tools=agents&agents=x&agent=foo` gives `Caller(agent="foo", tools="agents", agents=Selection.parse("x"))`.
  - `test_a_bad_selection_is_refused`: it raises `InvalidSelection`.
  - `test_carried_keeps_the_mode_and_selection`: for `?tools=agents&agents=x`, `carried(req)` holds `hotline-carried-tools: "agents"` and `hotline-carried-agents: "x"`. With neither given, both are None.
  - `test_a_worker_reads_the_carried_mode_and_selection`: on Task 1's worker setup, with no query, the caller has `tools == "agents"` and the selection `x`.
  - `test_a_live_request_ignores_carried_mode_and_selection`.
- [ ] **Step 2: Run them.** `pytest tests/test_caller.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement per Design** ("The caller and the worker").
- [ ] **Step 4: Run them.** Expected: PASS. `tests/test_skeleton.py::test_the_caller_defaults_off_http` still passes, with `agents == EVERY`.
- [ ] **Step 5: Checks.** `ruff check .` and `pytest`.
- [ ] **Step 6: Commit.** `feat: read Hotline-Agents into the caller, and carry it to the worker`

### Task 4: The directory's matching and naming, and the scoped hub

**Files:**
- Modify: `kubed/hotline/hub/directory.py`, `hub/hub.py` (`accept`, `send`)
- Test: `tests/test_directory.py`, `tests/test_hub_accept.py`

**Interfaces:**
- Consumes: Task 2's models.
- Produces:
  - `Directory.select(scope: Selection) -> list[AgentTool]`;
  - `Directory.unknown(agent: str, scope: Selection) -> UnknownAgent`;
  - `cards(*, status="online", kind=None, scope=EVERY)`, `card(agent, *, scope=EVERY)` and `require(agent, *, scope=EVERY)`;
  - `Hub.accept(..., scope: Selection = EVERY)` and `Hub.send(..., scope: Selection = EVERY)`.

- [ ] **Step 1: Write the failing tests** (`tests/test_directory.py`'s `directory(agents)` helper):
  - `test_select_every_agent_by_name`: with `EVERY`, the tools are each agent's name, in config order, offline agents included (ruling 2).
  - `test_select_by_address_name_and_namespace`: `"x/a, b, y/*"`.
  - `test_an_item_matching_nothing_adds_nothing`.
  - `test_an_alias_names_the_tool`: `"reviewer=x/a"` gives `[("reviewer", x/a)]`.
  - `test_an_alias_beats_a_wildcard` (Review Focus 4): `"r=ns/a, ns/*"` gives `r` and `b`.
  - `test_two_aliases_for_one_agent_are_refused` (Review Focus 4): `"r=a, s=a"` gives `"Hotline-Agents item 2 's=a' names 'a' again as 's'; it is 'r' already."`.
  - `test_shared_names_become_namespace_name`: `x/a` and `y/a`, unaliased, give `x__a` and `y__a`; with `"r=x/a, y/a"` they give `r` and `a`.
  - `test_a_clash_with_an_alias_is_refused`: `"b=x/a, b"` gives `"Hotline-Agents item 2 'b' gives the tool name 'b', which item 1 'b=x/a' gives too."`.
  - `test_a_long_namespace_name_is_left_out_and_logged`: two agents named `a`, in two 62-character namespaces, would be 65-character tools. Both are left out, and `caplog` has a WARNING for each, naming it and asking for an alias. A third agent, `b`, is still listed.
  - `test_cards_and_require_are_scoped` (MCP-24): with `"a"`, `cards()` is `[a]`, and `require("b", scope=…)` raises `"Unknown agent 'b'. Available agents in this session's Hotline-Agents selection: a. Call list_agents to inspect."`.
  - `test_an_empty_match_selects_nothing` (Review Focus 5): `"nobody"` gives `select == []`, and `require("a", …)`'s text ends `selection: none. Call list_agents to inspect.`.
  - `test_every_keeps_mcp_9s_text`: the existing unknown-agent tests pass unchanged.
  - In `tests/test_hub_accept.py`, `test_accept_is_scoped`: `accept("alice", SendRequest(to="assistant", …), scope=Selection.parse("other"))` raises the scoped `UnknownAgent`, and creates no task.
- [ ] **Step 2: Run them.** `pytest tests/test_directory.py tests/test_hub_accept.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement per Design** ("Matching and naming"). `card` builds its refusal with `unknown`. `select` builds cards with `_card`, and builds no backend.
- [ ] **Step 4: Run them.** Expected: PASS on memory; on Redis when `HOTLINE_TEST_REDIS_HOST` is set.
- [ ] **Step 5: Checks.** `ruff check .` and `pytest`.
- [ ] **Step 6: Commit.** `feat: the directory selects and names agent tools (MCP-24, MCP-25)`

### Task 5: Scoped `list_agents` and `send_message`, and `via`

**Files:**
- Modify: `kubed/hotline/mcp/tools.py`
- Test: `tests/test_tools.py`

**Interfaces:**
- Consumes: Task 3's `Caller.agents` and Task 4's scoped directory and hub.
- Produces: `via_of(hub: Hub, caller: Caller, to: str) -> str`. `deliver` passes `scope=caller.agents` to `accept` and `send`.

- [ ] **Step 1: Write the failing tests** (served over in-process HTTP, as `tests/test_visibility.py` does):
  - `test_list_agents_lists_only_the_selection`: `Hotline-Agents: assistant` with two configured agents lists one.
  - `test_send_message_outside_the_selection_is_unknown` (MCP-24): the text names the selection, and no task is created.
  - `test_via_is_the_agent_tool_in_the_agents_mode`: `via_of` gives `assistant` with `tools="agents"`, `send_message` with `tools="directory"`, and `send_message` for an unselected `to`.
  - `test_send_message_by_name_in_the_agents_mode_names_the_agent_tool`: an `input_required` result's `status_message` is `"Waiting for approval: call assistant(task_id='…', decision='approve'|'reject')."`.
  - `test_the_input_schemas_are_unchanged`: `list_agents`' and `send_message`'s `parameters` equal what they were before this task. Snapshot them in the test.
- [ ] **Step 2: Run them.** `pytest tests/test_tools.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement per Design** ("The hub and the tools"). `send_message` computes `via` with `via_of` inside `refusals()`, then calls `deliver`.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Checks.** `ruff check .`, `pytest` and `python scripts/generate_wiki.py --check` (unchanged).
- [ ] **Step 6: Commit.** `feat: scope list_agents and send_message to the selection (MCP-24)`

### Task 6: The `agents` mode: list and call agent tools (MCP-4, MCP-26, MCP-27)

**Files:**
- Create: `kubed/hotline/mcp/agent_tools.py`
- Modify: `kubed/hotline/mcp/visibility.py`, `components.py` (`HotlineVisibility(lambda: mcp.resolve(Directory))`)
- Test: `tests/test_agent_tools.py`, `tests/test_visibility.py` (`test_agents_mode_is_the_33_blank` goes; `test_the_listings_per_mode` loses nothing)

**Interfaces:**
- Consumes: Task 1's findings (the rewrite and the copy), Task 4's `select`/`unknown`, and Task 5's `via_of`.
- Produces: `agent_tool(send: Any, selected: AgentTool) -> Any`; `describe(card: AgentCard) -> str`; `HotlineVisibility(directory: Callable[[], Awaitable[Directory]])`; `async _rewrite(context, caller, directory) -> context`.

- [ ] **Step 1: Write the failing tests:**
  - `test_describe`: description, `Skills: Review, Test.` and `Sends a message to x/a through Hotline; pass context_id to continue a conversation.`, joined by newlines. A card with only the default skill has no `Skills:` line.
  - `test_describe_cuts_the_description_first`: a 2000-character description gives exactly 1024 characters, ending with the `Sends …` line, and the description part ends `…`.
  - `test_an_agent_tool_is_send_message_without_to`: `parameters` has no `to` in `properties` or `required`, and its other properties equal `send_message`'s. The annotations, output schema and title (`card.title`) are as Design says.
  - `test_agents_mode_lists_the_selected_tools` (the issue's "done when"): with `Hotline-Tools: agents` and `Hotline-Agents: a, ns/b`, a legacy-era client lists `["a", "b", "get_task"]`, and each agent tool shows `execution.taskSupport == "optional"`.
  - `test_agents_mode_hides_get_task_from_a_tasks_client`: the same listing lists `["a", "b"]`.
  - `test_a_call_runs_as_send_message`: `call_tool("a", {"message": "hi"})` runs a turn for `default/a`, path B, and returns MCP-11's output.
  - `test_an_agent_tool_takes_no_to` (Review Focus 2): `call_tool("a", {"to": "b", "message": "hi"})` is a `ToolError` `"a sends only to its own agent; it takes no 'to'."`, and nothing is sent.
  - `test_a_stale_agent_tool_is_unknown` (MCP-27): with `Hotline-Agents: a`, `call_tool("b", {...})` in the `agents` mode gives the scoped unknown-agent text.
  - `test_an_agent_tool_is_callable_in_every_mode`: in `directory` mode, `call_tool("a", …)` runs. An unknown name there is FastMCP's unknown-tool error.
  - `test_a_tasks_client_gets_a_create_task_result` (MCP-27): `call_tool_task(client, "a", {"message": "hi"})` gives a task, and `await task.result()` is MCP-11's output.
  - `test_the_query_form_survives_path_a` (Review Focus 3): served at `…/mcp?tools=agents&agents=a&agent=foo`. A tasked call of `a` whose result is `input_required` gives `status_message` `"Waiting for approval: call a(task_id='…', decision='approve'|'reject')."`, and the task's `caller == "foo"`.
  - `test_a_bad_selection_is_invalid_params`: `Hotline-Agents: Bad` fails `tools/list`, a `tools/call` and a `task://` read with code -32602 and the item's text, in each mode.
  - `test_directory_and_off_are_unchanged`: #6's listings, with no selection.
  - `test_no_list_changed_is_sent` (ruling 1, as Task 1's finding 4 leaves it): a session that lists, calls an agent tool and lists again receives no `notifications/tools/list_changed`. The declaration is FastMCP's, pinned by `test_fastmcp_declares_tools_list_changed`.
- [ ] **Step 2: Run them.** `pytest tests/test_agent_tools.py tests/test_visibility.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement per Design** ("Agent tools"), with Task 1's call shapes. Drop `_agents` from `LISTINGS`, and update the module docstring.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Checks.** `ruff check .`, `pytest`, `python scripts/generate_wiki.py --check` and `python -m kubed.mcp.generate kubed.hotline.main:create_app --check` (both unchanged).
- [ ] **Step 6: Commit.** `feat: the agents mode lists and calls one tool per agent (MCP-4, MCP-27)`

### Task 7: The `agents` mode's instructions (MCP-20)

**Files:**
- Modify: `kubed/hotline/mcp/instructions.py`. ~~and `components.py` if Task 1 needs it~~ It doesn't: `instructions` stays sync and takes no `Directory` (finding 5).
- Test: `tests/test_visibility.py` (`test_instructions_per_mode` loses its blank check)

**Interfaces:**
- Consumes: Task 1's finding 5. ~~and Task 4's `select`~~ A sync `instructions` can't await it.
- Produces: `INSTRUCTIONS["agents"]`, with the text in Design.

- [ ] **Step 1: Write the failing tests:**
  - ~~`test_agents_instructions_name_the_tools`~~, ~~`test_agents_instructions_stay_under_800`~~ and ~~`test_agents_instructions_with_no_agent`~~: struck by finding 5. `{tools}` and the no-agent line both need `Directory.select`, which a sync `instructions` can't await.
  - `test_agents_instructions_name_no_tool` (finding 5's fallback): with `Hotline-Tools: agents` and `Hotline-Agent: alice`, the text holds `'alice'`, `Each tool except get_task sends to one agent.`, `get_task` and `decision`, in under 800 characters. It is the same for `Hotline-Agents: a, ns/b` and for `Hotline-Agents: nobody`.
  - `test_a_bad_selection_gives_the_built_instructions`: the result is None.
- [ ] **Step 2: Run them.** `pytest tests/test_visibility.py -v -k instructions`. Expected: FAIL.
- [ ] **Step 3: Implement per Design** ("Instructions"), and Task 1's finding 5: the second line is always `Each tool except get_task sends to one agent.`
- [ ] **Step 4: Run them.** Expected: PASS. `grep -rn NotImplementedError kubed/` shows only #7's blanks.
- [ ] **Step 5: Checks.** `ruff check .` and `pytest`.
- [ ] **Step 6: Commit.** `feat: instructions for the agents mode (MCP-20)`

### Task 8: Changelog, AGENTS.md and the wiki

**Files:**
- Modify: `CHANGELOG.md` (`[Unreleased]` only), `AGENTS.md`, `wiki/superpowers/specs/mcp-surface.md`

- [ ] **Step 1: CHANGELOG `[Unreleased]`, Added:**
  - `Hotline-Tools: agents` shows each selected agent as a tool of its own, which sends to that agent as `send_message` does.
  - `Hotline-Agents` (or `?agents=`) scopes a session to some agents, with aliases (`reviewer=ns/name`) and whole namespaces (`ns/*`).
- [ ] **Step 2: AGENTS.md "Learned invariants"**, one bullet each:
  - An agent tool is never registered. `HotlineVisibility` copies `send_message`'s `Tool` per selected agent, and rewrites the call to `send_message` with `to` set before the tasks extension. Matching, naming and the unknown-agent text are `Directory`'s (`select`, `unknown`).
  - A worker has no query string. The mode and the selection reach it through the carry (`hotline-carried-tools`, `hotline-carried-agents`), as the agent does.
- [ ] **Step 3: Wiki**, committed by the job to the wiki's `issue-33` branch:
  - **MCP-23:** "In Epic 1 the selection matches the configured agents, whatever their `enabled` flag; boxes (MAIL-4) join through the directory in Epic 2." Add what this plan decided: empty items are skipped, items are named by position and quoted only when safe, an agent has one tool, and refusals are invalid params.
  - **MCP-26:** the `Skills:` line is only for configured skills, the cut takes the description first, and a call that passes `to` is refused.
  - **MCP-11:** in the `agents` mode, `via` is the agent's tool even for `send_message` called by name.
  - **MCP-28:** the row reads "Epic 2, with members", and says the capability is "declared by FastMCP from Epic 1; sent from Epic 2" (Dr K, 2026-12-05 02:43).
  - **MCP-20:** "in the `agents` mode the tools aren't named, because kubed-mcp 0.10 calls `instructions` synchronously" (Dr K, 2026-12-05 02:43; an async callback is on the kubed-mcp candidates list).
  - **Drop *(proposed)*** from MCP-23 to MCP-27, and remove the *Open* notes naming #33 under MCP-1, MCP-3, MCP-4, MCP-11 and MCP-20.
- [ ] **Step 4: Checks.** `ruff check .`, `pytest`, `python scripts/generate_wiki.py --check` and `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`. All pass.
- [ ] **Step 5: Commit.** `docs: changelog, invariants and spec rows for agent tools`
