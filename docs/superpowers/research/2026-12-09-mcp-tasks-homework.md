# #100's homework: MCP tasks, elicitation and cancel

Research for #100 ("Approvals and cancel over MCP tasks: input_required, tasks/update and
tasks/cancel replace decision"), done 2026-12-09/10 on branch `issue-100` (Hotline 0.3.0 + #99).
Nothing in Hotline changed.

**Verified** means a source was read or a run was made: a file and line in the installed
packages (`.venv`, FastMCP 4.2.8 / fastmcp-slim, fastmcp-tasks 4.2.8, `mcp` 2.3.0, pydocket,
kubed-mcp 0.12.0), a doc URL, or a live run. **Inferred** means read from code or docs but not run.

The live runs:

- **R1.** A FastMCP client against the deployed Hotline 0.3.0 (one n8n agent, `bubbles`):
  `send_message` as an MCP task, polled to `completed`; a second one cancelled with `tasks/cancel`
  while `working`, then `a2a://tasks/<tsk_…>` read.
- **R2.** Headless Claude Code 2.1.332 (`claude -p --input-format stream-json --output-format
  stream-json --verbose`, `CLAUDE_AUTO_BACKGROUND_TASKS=1`, `--strict-mcp-config`) against that
  Hotline through a logging proxy, asked to send and then `TaskStop` the call. The proxy logged
  every request and answer.
- **R3.** A probe FastMCP server with one `task=` tool that returns an `InputRequiredResult`
  holding a confirm-only form elicitation. First a FastMCP client answered it with `tasks/update`;
  then headless Claude Code (as in R2) called it, with an `Elicitation` hook configured that logs
  and accepts.

## 1. Which tasks spec FastMCP 4.2.8 and fastmcp-tasks implement

**Answer: SEP-2663, the 2026-07-28 tasks extension, and only it.** A server can raise
`input_required` with `inputRequests` and handles `tasks/update`. The 2025-11-25 shape
(`elicitation/create` sent from inside a task with related-task metadata) does not exist here.
**Verified.**

- `fastmcp_tasks/extension.py:79` and `:158`: `tasks/get`, `tasks/update` and `tasks/cancel` are
  bound only for `MODERN_PROTOCOL_VERSIONS`, which is `("2026-07-28",)`
  (`mcp_types/version.py:41`).
- `fastmcp_tasks/extension.py:252`, `:290`: `intercept_tool_call` tasks a call only on the modern
  era and only when that request's `_meta` declares `io.modelcontextprotocol/tasks`. A legacy
  (`initialize`) client never gets a task: the SDK strips `capabilities.extensions` from the
  handshake. With `TaskConfig(mode="optional")` that client runs the tool in the foreground (path B).
- **How a task asks: the guard pattern, "end and re-enter".** `fastmcp_tasks/input_loop.py:127`
  (`reentrant_task_fn`): the tool body *returns* an `mcp_types.InputRequiredResult` with
  `input_requests` (and optionally `request_state`). The wrapper stores them in Redis (`:211`
  `store_outstanding`) and **ends the Docket execution**: no worker is held while it waits.
  `tasks/get` then reports `input_required` with `inputRequests` (`handlers.py:335`).
- `tasks/update` (`handlers.py:373`) maps the answers back to the tool's own keys, and when every
  request is answered it **enqueues a new leg that runs the tool body again from the top**, with
  `ctx.input_responses` and `ctx.request_state` set (`fastmcp/server/context.py:391`, `:412`).
  Unknown or already-answered keys are a silent no-op. Partial answers are kept.
- Keys: the client sees surfaced keys minted as `<mcp task id>:<hex>`
  (`input_store.py:117`), never the tool's own key; `translate_responses` (`:326`) maps them back.
- `tasks/cancel` (`handlers.py:485`) writes a cancel marker that outranks the execution state,
  clears the outstanding inputs and cancels the live Docket execution (a `CancelledError` in the
  tool body). It is idempotent and leaves a finished task as it is.
- `ctx.elicit()` inside a task raises `ToolError` (`fastmcp/server/context.py:83`, `:1119`), and on
  the modern era it raises in the foreground too. FastMCP's own server-to-client `elicitation/create`
  survives only on a legacy foreground call.
- Only tools can be tasks: `fastmcp_tasks/components.py:18` ("SEP-2663 is tools-only").
- **R3** proved the loop: `tasks/get` showed `status: input_required` with
  `inputRequests: {"<task id>:7db6a69ff32c4b9f": {"method": "elicitation/create", "params":
  {"mode": "form", "message": "Approve: deploy probe?", "requestedSchema": {"type": "object",
  "properties": {}}}}}`. A `tasks/update` with `{"action": "decline"}` re-ran the body with
  `ctx.input_responses == {"approval": ElicitResult(action="decline")}` and the original
  `request_state`, and the task ended `completed`.

**What is kubed-mcp's (quick-mcp's) to wrap.** Nothing is missing to build #100: kubed-mcp
re-exports `TaskConfig`, `Context` (with `input_responses` and `request_state`) and the whole
`mcp_types` as `kubed.mcp.protocol.types` (`InputRequiredResult`, `ElicitRequest`,
`ElicitRequestFormParams`, `ElicitResult`). Two things are worth a quick-mcp issue (**inferred**,
from code, not run):

- `INPUT_TTL_SECONDS = 3600` (`fastmcp_tasks/input_store.py:50`) is a constant: a parked task's
  outstanding requests and `request_state` expire after an hour, whatever the task's TTL. After
  that, `tasks/get` finds a completed leg with nothing outstanding and reports `completed` with no
  result.
- kubed-mcp's `TasksComponent(execution_ttl=900)` (`kubed/mcp/tasks.py:362`) is code-only (no
  config key), and Hotline passes none (`kubed/hotline/components.py:201`). See question 6 for why
  it matters.

The task shims (`answer_task`, `cancel_task`) work on Hotline's A2A tasks, not MCP tasks (a
client without tasks has none), so they are Hotline's own, not kubed-mcp's: one caller.

## 2. Claude Code 2.1.332 as the client

**Runs a task-capable `send_message` in the background: yes.** **Verified** (R2). Every request,
`server/discover` included, declares `"elicitation": {"form": {}, "url": {}}`,
`"roots": {"listChanged": true}` and `"extensions": {"io.modelcontextprotocol/tasks": {}}`. The
`tools/call` came back as a `CreateTaskResult` (`resultType: "task"`, `ttlMs: 900000`,
`pollIntervalMs: 1000`), and the stream showed `background_tasks_changed` and `task_started` with
`task_type: "mcp_task"`. The model got: "started server-side task … moved to the background as
task k6gftksl1 … To stop it, use TaskStop". Hotline's heartbeat reached it as `task_progress`
`summary: "bubbles (tsk_…) working..."`. Claude Code then polled `tasks/get` once a second.

- Where it applies (docs, [code.claude.com/docs/en/mcp](https://code.claude.com/docs/en/mcp),
  "MCP tasks that run on the server"): interactive sessions, and Agent SDK or `claude -p
  --input-format stream-json` sessions with `CLAUDE_AUTO_BACKGROUND_TASKS=1` and input kept open.
  A one-shot `claude -p "…"` gets no tasks (a plain call, path B). Never from a subagent, except in
  the cloud.
- On a legacy connection Claude Code strips `capabilities.tasks` and tools' `execution` (seen in
  the 2.1.332 bundle): it speaks only SEP-2663 tasks.

**`TaskStop` sends `tasks/cancel`: yes, and Hotline cancels the A2A task.** **Verified** (R2): the
proxy logged two `tasks/cancel` requests for the MCP task within the same second; each answered
`{"resultType": "complete"}`. Reading `a2a://tasks/<tsk_…>` afterwards gave
`state: "cancelled"`, `status_message: "cancelled by the caller"`. R1 shows the same from a FastMCP
client. Claude Code tells the model the cancel is fire and forget.

**Answers `inputRequests`: in an interactive session yes, headless no.**

- Interactive terminal: the task driver in the bundle polls `tasks/get`, takes the
  `elicitation/create` entries of `inputRequests`, resolves each (the Elicitation hook first, then
  the dialog) and sends `tasks/update {taskId, inputResponses}`. A request of any other kind, or
  one it cannot serve, makes it send `tasks/cancel`. A dismissed dialog (`cancel`) is put aside, not
  sent, and can be reopened from `/tasks`. **Verified** from the bundle and the docs ("Answer a
  question from an MCP task"), **not run**: the elicitation dialog can't be driven headless.
- `claude -p` and the Agent SDK: Claude Code sends `tasks/cancel` at once, **without running
  `Elicitation` hooks** or the SDK's `onElicitation`. **Verified** (R3): debug log `Task …: cannot
  show an input request (this session is non-interactive); the task will be cancelled`, then
  `cancel sent`; the stream's `task_notification` said "the task asked the user a question that
  this session cannot show yet, so Claude Code asked the server to cancel it". The configured hook
  never ran (its log stayed empty), and the probe's tool never got a second leg. The docs say the
  same.
- VS Code: cancels the task unless an `Elicitation` hook accepts it; desktop app: a prompt may open
  while Claude is still replying (docs). **Not run.**

Not tested: the interactive dialog itself, how it draws a form with no properties, VS Code, and
answering late from `/tasks`.

## 3. `resources/read` as a task

**No.** SEP-2663 lists only `tools/call` as task-capable ("This specification may be extended to
support tasks over other request types in the future"):
[SEP-2663](https://modelcontextprotocol.io/seps/2663-tasks-extension), "Supported Methods".
FastMCP implements tools only (`fastmcp_tasks/components.py:18`; the interceptor is
`intercept_tool_call`). Claude Code's `readResource` is a plain cached `resources/read` request
with no task or `input_required` handling (bundle). **Verified** (spec, FastMCP source);
Claude Code **inferred** from its bundle, not run.

Separately, MRTR (not tasks) lets `resources/read` answer `input_required`
([MRTR](https://modelcontextprotocol.io/specification/2026-07-28/basic/patterns/mrtr)),
but nothing here relies on it. `a2a://tasks/{id}` stays a plain read with `?wait=`.

## 4. kagent's payloads

From kagent's docs ([agents-via-mcp](https://kagent.dev/docs/kagent/latest/examples/agents-via-mcp),
[human-in-the-loop](https://kagent.dev/docs/kagent/latest/agents/human-in-the-loop)); source not
read. **Verified** against the docs.

- `invoke_agent` blocks for a client without the tasks extension. With it, the call returns a
  `CreateTaskResult` with an opaque id `v1.<encoded reference>` (the Session and the A2A task),
  `ttlMs: null` and `pollIntervalMs: 1000`. A blocking call can't show a question: "an agent that
  pauses leaves that call waiting".
- The A2A pause (`INPUT_REQUIRED` with a `tool_approval_request` or an `ask_user_request` in the
  status message) becomes `status: "input_required"`, `statusMessage` = the question, and one
  `inputRequests` entry keyed by a request id, an `elicitation/create` in form mode.
- **A question**: one string field per question (`response`, or `response_1`, `response_2`, …),
  `enum` for fixed choices, an array for multiple answers, `required`,
  `additionalProperties: false`.
- **A tool approval**: one boolean field per pending tool call, `approve_1`, `approve_2`, …; an
  answer must decide every one.
- **The answer**: `tasks/update {taskId, inputResponses: {<request id>: {"action": "accept",
  "content": {"response": "PostgreSQL"}}}}`, answered `{"resultType": "complete"}`; the task goes
  back to `working`. `decline` or `cancel` tells the agent the person refused. A key that doesn't
  match is `-32602` and the task stays `input_required` (FastMCP instead ignores it).
- kagent maps it onto its A2A answer: `{"type": "tool_approval_response", "approvals": [{"id": …,
  "approved": true}, {"id": …, "approved": false, "rejection_reason": …}]}`.
- `tasks/cancel` stops a working run. Approval is policy per tool binding (`mcp.requireApproval`);
  the kagent CLI can't answer a pause at all.

## 5. Claude Code's `Elicitation` hook

Docs: [code.claude.com/docs/en/hooks](https://code.claude.com/docs/en/hooks) (Elicitation,
ElicitationResult). **Verified** from the docs and the 2.1.332 bundle; the headless part by R3.

- **Input**: the common fields, `hook_event_name: "Elicitation"`, `mcp_server_name`, `message`,
  and optional `mode` (`form` or `url`), `url`, `elicitation_id`, `requested_schema`. The matcher
  matches the MCP server's name.
- **Output**: exit 0 with `{"hookSpecificOutput": {"hookEventName": "Elicitation", "action":
  "accept" | "decline" | "cancel", "content": {…}}}`. The server gets that answer and no dialog
  shows. Exit 2 declines. No output leaves it to the dialog.
- **Auto-answer: yes**, wherever the hook runs. `ElicitationResult` sees a person's answer
  afterwards, and can rewrite it or block it (decline); it doesn't run when a hook answered.
- **Task `inputRequests`: the hook runs in an interactive session and in VS Code, not under `-p` or
  the Agent SDK.** In the bundle, a task's elicitation goes through the same dialog handler, which
  runs the hooks first, only when the session is interactive; otherwise the task is cancelled
  (R3, and the mcp docs: "claude -p runs and Agent SDK sessions: Claude Code asks the server to
  cancel the task, without running your Elicitation hooks").
- So **headless, no hook can answer an approval on an MCP task**. A headless caller avoids the
  pause by policy, or runs without tasks (a one-shot `-p` call is path B) and answers through the
  shim.

## 6. The MCP task's TTL

**Verified** (R1, R2 and source).

- `CreateTaskResult` and every `tasks/get` carry `ttlMs: 900000` and `pollIntervalMs: 1000`
  (`hub.poll_interval`). `ttlMs` is Docket's `execution_ttl` (`creation.py:103`), which kubed-mcp
  sets to 900 s by default (`kubed/mcp/tasks.py:362`, `:405`); Hotline passes none.
- It has nothing to do with `hub.task_ttl` (86400 s), which is how long Hotline keeps the A2A record
  after its last write. The MCP task is a 15-minute window onto that record; the record outlives it.
- What expires (**inferred** from code): Docket keeps a finished execution's record for
  `execution_ttl` (`docket/docket.py:146`). The routing keys get `execution_ttl` + 15 min
  (`creation.py:48`) and slide on each poll (`handlers.py:163`), but the execution record doesn't.
  So a result is readable for about 15 minutes after the task ends, and **a task parked in
  `input_required` loses its execution record 15 minutes after it parked, after which `tasks/get`
  answers "not found"**. The outstanding inputs themselves last an hour (`INPUT_TTL_SECONDS`).
- The spec makes `ttlMs` "duration from creation", says it may change, and lets a server mark a task
  `failed` after it elapses ([SEP-2663](https://modelcontextprotocol.io/seps/2663-tasks-extension)).
  FastMCP reports a constant. Claude Code treats it as a backstop from each status it reads.
- The MCP task id isn't Hotline's: fastmcp-tasks mints it, and the A2A `tsk_…` shows only in the
  heartbeat's `statusMessage` and the final result. kagent encodes its A2A reference in its task id;
  Hotline can't, as the extension mints the id.

## 7. The shims' answer shape

**Recommendation** (the shape is **verified** against `mcp_types.ElicitResult` and R3; the rest is
design).

- An n8n approval is one elicitation, form mode, with **no fields**:
  `{"method": "elicitation/create", "params": {"mode": "form", "message": "<agent> asks to run
  <tool>: <what>. Approve?", "requestedSchema": {"type": "object", "properties": {}}}}`. The choice
  is the action: `accept` → `POST {approved: true}`, `decline` → `POST {approved: false}`.
  `cancel` (dismissed) answers nothing: the request stays pending, and on a tasks client the
  re-entered leg asks again. kagent's `approve_N` booleans exist to decide several tool calls in
  one request; an n8n approval is one.
- `answer_task(task_id, input_id, response)`, where `response` **is an `ElicitResult`**:
  `{"action": "accept" | "decline" | "cancel", "content": {…}?}`, validated with
  `mcp_types.ElicitResult`. That is byte for byte the value under `inputResponses[<key>]` in a
  `tasks/update` to the same elicitation. Only the key differs: the shim takes Hotline's own
  `input_id` (as `pending_inputs` lists it), while a tasks client sends the key fastmcp-tasks
  surfaced; fastmcp-tasks maps that key to the tool's own key, so making the tool's key Hotline's
  `input_id` keeps one namespace inside Hotline.
- `content` stays optional, so a later member's question (#21) can be a form with fields and the
  same shim answers it.
- `pending_inputs` in MCP-11's output (and `a2a://tasks/{id}`) should carry the same elicitation
  (`message`, `requestedSchema`) so a shim caller sees what a tasks client sees.
- Not tested: how Claude Code's dialog draws a form with no properties (**inferred** to be a plain
  accept / decline).

## What this means for #100's plan

- **Headless can't answer.** Point 1's "Headless, a client hook answers it (Claude Code's
  `Elicitation` hook)" is wrong for Claude Code 2.1.332: under `-p` and the Agent SDK a task that
  asks is cancelled without running the hook. Only interactive (and VS Code, with a hook) answer.
  Headless callers either avoid the pause by policy or use path B and `answer_task`. MCP-15's note
  stays true for headless Claude Code and the SDK, and should say so precisely.
- **Parking cancels in headless sessions, and cancel now means cancel.** With point 2, a headless
  tasks caller whose turn reaches an approval ends with the A2A task *cancelled* (Claude Code sends
  `tasks/cancel`). Today it gets the view back and can answer. Decide whether that is acceptable or
  whether a send keeps today's "end the MCP task at `input_required`" for some callers; nothing
  on the wire tells a headless client from an interactive one at `tools/call`.
- **Re-entry runs `send_message` again from the top.** fastmcp-tasks has no in-place resume: on
  `tasks/update` the whole body runs again. Path A must read `ctx.input_responses` /
  `ctx.request_state` first, and on a resume answer the approval and wait, never accept or send
  again. Put the A2A task id and the input id in `request_state`; check the carry and
  `caller_of()` on a re-entered leg (inferred to be restored from the snapshot; test it).
- **No worker is held while parked**, so the wait is durable state, not a waiting coroutine:
  the heartbeat stops, and a mail or member input needs no held execution either.
- **The input timeout (point 4) must fit under the MCP TTLs**: a parked task's Docket record dies
  after `execution_ttl` (900 s today) and its inputs after 3600 s (a fastmcp-tasks constant). Pass
  `TasksComponent(execution_ttl=…)` above the input timeout, keep the timeout under an hour, and
  mark the A2A task `failed` when it lapses. A quick-mcp issue for making `INPUT_TTL_SECONDS`
  configurable is worth filing.
- **`TaskStop` already works** end to end for a turn (R2); point 2's mail change (cancel the task,
  not only the wait) is still needed, since the mail branch's wait is outside the cancel handler.
- **`resources/read` can't be a task**: reading and listing stay resources, as proposed.
- **Shims**: `answer_task(task_id, input_id, response: ElicitResult)` and `cancel_task(task_id)`,
  Hotline's own. An n8n approval is a no-field form: accept = approve, decline = reject.
- **Clients without tasks** (Codex CLI and Gemini CLI speak only `initialize`, and one-shot
  `claude -p`) all land on path B, so the shims are what they use; a tasks client never sees them.
