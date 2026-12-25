# One inbox per name (handoff)

> **History.** Written on 2026-12-25 for the agent of [epic #142](https://github.com/kubed-io/hotline/issues/142). It carries over what the design talk
> of 24 and 25 December knew and [the design](2026-12-24-one-inbox-per-name-design.md) doesn't say: why
> each thing was ruled, what was measured, what was tried and dropped, and what nobody has checked. Where the
> two differ, the design wins.

## Where it stands

- The design is approved. Nothing is built, no spec row is written and no sub-issue exists.
- **Yours to do:** put the requirements into the [spec](https://github.com/kubed-io/hotline/wiki/Specification) as
  *(proposed)* rows, write the plan, and make the sub-issues. The table under "The work" is a proposal, not an order.
- **Two repositories, one epic.** The Claude Code plugin in
  [talent-show](https://github.com/kubed-io/talent-show/tree/main/plugins/hotline) is part of this. Treat them as one.
- **What starts jobs is outside this epic.** Another agent works on that. The notification in the design is the
  whole contract between the two, so tell it when that contract changes.

## Read first

1. The design, whole.
2. Your own `AGENTS.md`. Many of its learned invariants are about members, wakes and one-use read addresses, and
   go with them.
3. For signing in: selenium-flow's
   [`principal.py`](https://github.com/kubed-io/selenium-flow/blob/main/kubed/selenium_flow/principal.py) and
   [`http/auth.py`](https://github.com/kubed-io/selenium-flow/blob/main/kubed/selenium_flow/http/auth.py). For signed
   addresses: its [`http/links.py`](https://github.com/kubed-io/selenium-flow/blob/main/kubed/selenium_flow/http/links.py).
4. For a client's short name: kubed-mcp's
   [`client.py`](https://github.com/kubed-io/quick-mcp/blob/main/kubed/mcp/client.py). For finding providers:
   `kubed/hotline/backends/discovery.py` here.

## What Dr K ruled, and why

- **Simpler, and closer to A2A.** "I think trying to support all the peer agents overcomplicated things in
  general." When in doubt, drop it.
- **No join.** Connecting and using the server is enough.
- **The header's name is the workspace's one inbox.** Any chat there may answer as it. A second inbox is the same
  server added again under another name. Chats side by side use their harness's own tools.
- **An IDE chat is opt-in.** A workspace that gave no name sees one friendly line and no Hotline agents, and can't
  send. A job takes part by itself, since it has a clear start and end.
- **A shared name is an edge case.** Subject and client keep two such inboxes apart, and the docs still tell people
  to use different names.
- **Notify until the mail is taken,** whatever the transport. Hotline has an interface and ships a webhook and a Redis
  provider. Somebody else can add RabbitMQ as a package.
- **MCP tasks are how an answer comes back.** They worked best so far.
- **The plugin does as little as possible.** `ListAgents` with our block was liked, because agents use that tool anyway
  and it reminds them that Hotline exists. The monitor that always ran was annoying. Replacing `SendMessage` was a
  mistake: the model kept believing it had no tool to send with.
- **"Check your mail" is how missed mail is read.** The monitor is there only for a chat that asks for it.

## What was measured

Probes ran against 0.7's code on 2026-12-24.

- **Traces of 18 to 24 December:** hundreds of `join`, no `leave`, no `send_message`. 26 of 28 listed agents were
  members that had gone.
- **The core already works for an agent that isn't there.** A send to an unused name in an `open` namespace is
  `TASK_STATE_SUBMITTED` in 7 ms, and the webhook goes out in 12 ms.
- **A webhook that fails once is lost.** After one `503` there was no second try, only `stuck` after 15 minutes. This
  is why notifications repeat.
- **Two senders under one name cancel each other's task.** So do two anonymous ones. This is why each send becomes a
  task of its own.
- **A send to a member holds 30 seconds by default and 90 at most,** as an MCP task too. So the task ends with "still
  working", and the answer never wakes the chat.
- **Mail that was taken and not acknowledged comes back after about 32 seconds.** That is meant.

## Facts that are easy to get wrong

- **A gateway may take the JWT off.** agentgateway removes a token it validated, unless the route passes it on. Until
  then Hotline sees no subject at all. Changing the deployment is not part of this epic, but issue 2 does nothing
  there without it.
- **The client's name behind a gateway** may be the gateway's own. kubed-mcp skips `agentgateway` and falls back to the
  `User-Agent`, where Antigravity only says `Go-http-client`. `Hotline-Client` settles it.
- **A library's `_` names can't wait.** kubed-mcp gives `waits` to items only, so the inbox read is `next`.
- **`label:` in `accepts`** counts only for a proven member today. With members gone nobody proves a label.
- **A second open task in one conversation is refused today** (`ContextBusy`). Mail gets past it only by superseding.
- **A parked MCP task reports `input_required`,** not `working`, and only its client resumes it.
- **The default lifetime of an MCP task is 2,100 seconds,** which is shorter than the hour an answer may take.
- **Docket runs twenty jobs at a time** (`components.py`). Twenty waits that each hold a worker would stop every other
  send, which is what requirement 8 tests.

## Tried or weighed, and dropped

| Idea | Why not |
|---|---|
| A tool of the plugin that wraps the send | A plugin's tool can't be an MCP task |
| The plugin hands mail over with every prompt | "Check your mail" does it with no plugin code |
| A tool `wait_for_mail` for an idle chat | The listen address needs no extra tool and wakes for each message |
| An address for each chat, by `member_id` | Most of the code to remove exists for it, and nobody used it |
| The raw `User-Agent` to tell clients apart | It carries a version, and Antigravity's names only a library |
| Something outside listening on Hotline's internal Redis topics | They are Hotline's own. The `redis` provider publishes on a channel of its own |
| Hotline starting an agent | It signals. Who starts jobs decides |

## Nobody has checked

- MCP tasks in Antigravity and Codex.
- `Monitor` with a WebSocket, started by an agent on an address like ours, and WebSockets through agentgateway.
- `send_message` as an MCP task in VS Code. Claude Code's docs say it works from 2.1.331; we haven't seen it.
- Two Hotline servers in one workspace.

## Along the way

- The kubed-harness skill in talent-show describes MCP tasks as of Claude Code 2.1.316. Its page
  `providers/claude/references/mcp.md` wants the rules that the design quotes. Do it with the first plugin issue.
- The open issues that this overtakes are listed in the design. Close each one when the work that replaces it merges,
  not before.
- The plans that #112 names for #101 and #21 were never pushed, and are older than this design. Plan both anew if they
  are still wanted.
