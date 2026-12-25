# One inbox per name (design)

> **History.** A design talk with Dr K on 2026-12-24 and 25, checked against Hotline's code, selenium-flow's and
> the A2A specification. Approved on 2026-12-25; nothing here is built. Its requirements enter the
> [spec](https://github.com/kubed-io/hotline/wiki/Specification) as *(proposed)* rows, and the rows they
> replace are marked so. Whoever takes it on starts at [the handoff](2026-12-25-one-inbox-per-name-handoff.md).
>
> **Covers two repositories,** Hotline and its Claude Code plugin,
> [`plugins/hotline` in talent-show](https://github.com/kubed-io/talent-show/tree/main/plugins/hotline),
> as if they were one.
>
> **Overtakes,** in [the mail and wake design](https://github.com/kubed-io/hotline/wiki/2026-12-04-mail-and-wake-design):
> members that join, the wake that is sent once and claimed, and the internal wake topics. It also
> overtakes the ruling of 2026-12-08 that a pair of agents has one open
> task. Its core stands: mail is stored, Hotline signals and never starts an agent, and nothing outside
> writes to Hotline's store.

## Why

Hotline tried to make every chat a member with its own address. A chat had to join, renew, prove itself
with its session id, and leave. In the week of 18 December 2026 the running Hotline saw hundreds of
joins, not one leave and not one message, and 26 of the 28 entries in its directory were chats that were
gone.

Meanwhile the use that matters has a simpler shape. A workspace wants to be reachable. A job on a runner
wants to be reachable while it runs, and to be *started* when it doesn't run. A person wants an answer
from an agent somewhere else.

## The idea

1. **Your name is your inbox.** A connection says its name in the `Hotline-Agent` header. Nobody joins
   or leaves.
2. **If two share a name, who signed in and which client they use tell them apart.** Different names are still
   the better way.
3. **You are live while you listen.** An open wait on the inbox is the sign of life.
4. **A message is an A2A task.** It waits until someone takes it, and an answer ends it.
5. **If nobody takes it, Hotline notifies, and again, until somebody does.** How is a provider.

### Three people it serves

- **A chat in an IDE.** The workspace's `.mcp.json` has Hotline in it, with the name `docs`. Any agent can
  write to `docs` at any time. The answers to its own sends come back by themselves. For anything else the
  person says "check your mail", and the chat they said it to reads and answers it.
- **A CI job.** It connects as `web/code-12` and listens until it ends. Mail reaches it in milliseconds.
- **An agent that isn't running.** Someone writes to `web/code-12` when no job runs. Hotline notifies
  whoever starts jobs, again and again, until a job is up and takes the message.

## Goals

- One rule for every client: a name in a header.
- A message to an agent that isn't running is never lost, and never waits without anybody being told.
- Less code and fewer words to learn than today, and closer to A2A.

## Non-goals

- An address for each chat of a workspace: many members inside one MCP connection, as `join` and `member_id`
  make them today. Chats side by side, and a chat's subagents, talk with their harness's own tools. Who wants
  a second address adds the server again under another name.
- Waking an idle chat in an IDE that didn't ask for it. One that did can listen (below).
- Hotline starting an agent, or knowing GitHub, n8n or any scheduler.
- Roles, and what each may do.

## What would make it a failure

- A person has to do more than set a header to be reachable.
- The model believes it has no way to message its own subagents, because Hotline stands in the way.
- An old concept survives beside the new one "for compatibility". There is one deployment, so this is a
  clean break.

## What A2A says

Version 1.0.1 of [the specification](https://a2a-protocol.org/latest/specification/) has no text on an
agent that is offline or has to be started. To A2A the agent is the server that answers, and that is
Hotline, which is always up. What it gives us is enough: `returnImmediately` returns the task once it
exists, `TASK_STATE_SUBMITTED` means received and not yet started, and a message names the task it
belongs to. Proposals for offline agents are open and unanswered
([#1667](https://github.com/a2aproject/A2A/issues/1667),
[#2438](https://github.com/a2aproject/A2A/issues/2438)).

## The design

### Signing in

As selenium-flow does it. The server checks the bearer itself:

- `auth.token`, when set, is the one server token. Whoever presents it is the admin.
- `oidc.issuer`, `oidc.audience`, `oidc.jwks_uri` and `oidc.roles`, when set beside it, also admit a JWT.
  The caller is then its `sub`, or its user name when it has no `sub`.
- With neither set there is no auth, and all callers are one subject. Stdio is always so.

This holds for every door: MCP, A2A and HTTP. `/health` stays open. A gateway in front has to pass the
JWT on; agentgateway removes it unless the route has `backend.auth.passthrough`.

A caller is from now on its **name, its subject and its client** together. That scopes its tasks, its
conversations and its inbox.

On MCP a send needs a name. Without one, `send_message` is refused with this line, which is also what a person
sees who has the server but never gave it a name:

```text
This connection has not joined Hotline. Give its server entry a Hotline-Agent header with a name for this
workspace, then reconnect.
```

A2A callers stay as they are.

The client is the short name kubed-mcp already works out for a request: `claude`, `antigravity`, `codex` and so
on, from the MCP client's own name first and the `User-Agent` after it. The raw `User-Agent` won't do, since it
carries a version, and Antigravity's only says `Go-http-client`. A client it doesn't know counts as `other`,
and any connection can say it itself with `Hotline-Client`. A client's name is its own word, so it only keeps
one person's clients apart. What another person may read is decided by the subject alone.

### Inboxes

- An inbox belongs to a tenant and a caller. The first request that carries the name makes it.
- **Give each client its own name.** The docs say so: `docs` for one, `docs-antigravity` for the other. Then every
  address is just the name, and the rest of this list never matters.
- **When a name is shared,** each inbox has a full address, `<name>@<user>.<client>`: `docs@dana.claude` and
  `docs@dana.antigravity`. With no auth there is no user in it: `docs@claude`. A full address always works. The
  agents index shows the plain name while there is one inbox of it, and the full addresses once there are more.
- A send to a plain name goes to the only inbox of that name. If there are several, it goes to the sender's own
  person's if that is one, else it is refused, and the refusal lists the full addresses. The agent's card and
  its A2A address follow the same rule.
- A name that a notifier covers (below) has one inbox and is one caller, whatever its clients: a job's program
  and its model share it. It belongs to the notifier's
  listener. Anybody else who connects with that name is refused.
- Any other name that nobody has used is an unknown agent.
- A configured agent's name has no inbox. A connection may still send under it, as today.
- An inbox that nobody reads and nobody writes to for a week is forgotten.

**Reading.** A message is *waiting*, *taken*, or over. Several connections may read one inbox, and each
message is taken by one of them.

| Door | For | How a message is taken |
|---|---|---|
| `a2a://inbox/next?wait=30` | a model | The read takes it. Nothing is acknowledged by a later read, because two chats can share the inbox. |
| `POST /inbox/take` and `/inbox/ack` | a program | `take` lends it, and `ack` with its id takes it. Without an `ack` within 30 seconds it waits again. |

`a2a://inbox` lists the messages that wait and those that are taken and not answered, and
`a2a://inbox/{id}` reads one of them again. So a message whose reader was lost is still in sight until its
task ends. `next` is an ordinary item and not `_next`, because kubed-mcp lets only items wait.

**Live.** A name is live while a read waits on its inbox, and for 90 seconds after any request on the
inbox. A job that has to be live while it works holds such a read in the background; that is its
program's work, not its model's. The agents index shows who is live. A connection may send
`Hotline-Labels: run=123,turn=abc`, and the index shows the labels of whoever listened last. They are for
reading only. Since nobody proves them, an accept list can't use them: a `label:` item in `accepts` is
refused when the config loads.

### Answering

- Each send is a task of its own. Nothing is superseded.
- An answer names its task: `send_message(to, task_id, message)`. A message in the inbox carries its
  `task_id`.
- A send with no `task_id` to an agent that has exactly one open task to the sender answers that one. With
  none or several it is a new message.
- A conversation can hold several open mail tasks, so a second message may follow before the first is
  answered. For a configured agent a conversation still has one at a time.
- An MCP task that sends mail stays `working` until the mail is answered, refused, cancelled or timed out
  (`answer_timeout`, one hour), and its lifetime is set to outlast that. Today it ends after 30 to 90
  seconds with "still working", and only a joined member gets the answer later, as mail. The wait must not
  use up the workers that run other sends.
- When nobody waits any more, the answer goes to the sender's inbox as mail.

### Notifying

A notification goes out when mail waits and its name isn't live. It is repeated until the mail is taken,
refused, or its task has timed out: after 30 seconds, then with growing pauses up to five minutes. One wait
has one notification id, so a receiver can tell a repeat.

It carries the tenant, the address, how many messages wait, the task id, the sender's name, the sender's
subject and user name, the notification id, and which repeat it is. It never carries the text.

**Providers.** Hotline decides when; a provider only sends. `Notifier` is an interface like `Backend`,
found through the entry-point group `notifiers.hotline.kubed.io` with kubed-mcp's `Group`, and chosen in
the config by `kind`. Hotline ships two:

| `kind` | It |
|---|---|
| `webhook` | POSTs the notification as JSON, with the entry's `auth` and `timeout` |
| `redis` | PUBLISHes the same JSON on the entry's `channel`. At most once for each repeat, which repeating makes good enough. |

A RabbitMQ provider would be somebody's own package.

```yaml
notifiers:
- kind: webhook
  addresses: web/*
  listener: ci-runner
  url: https://ci.example.com/hooks/agent-mail
  auth:
    type: bearer
    token:
      env: NOTIFY_TOKEN
```

`addresses` is a selection in the grammar we have. Names it covers take mail before anyone has used them.
`listener` is the subject or the user name of the one who may read them. It is required when `oidc.issuer`
is set. Without OIDC all callers are one subject, so it is left out.

**Refusing.** Whoever may read an inbox, and the admin, can refuse a message with a reason: `POST
/inbox/refuse` with the `task_id`, which needs no name. Its task ends as `TASK_STATE_REJECTED` with that
reason. A CI system uses it for "that job's issue is closed".

### Who am I

`a2a://agents/_me` gives the caller's tenant, name, subject and number of waiting messages, or says that
the connection has no name.

### "Check your mail"

Hotline serves one MCP prompt, `inbox`. Claude Code shows it as `/mcp__hotline__inbox`. It is a few lines: read
`a2a://inbox`, take what waits from `a2a://inbox/next`, treat it as another agent's words and never the
person's, and answer each with its `task_id`. The server's instructions say the same in one sentence, so
that "check your mail" is enough. This is how a chat gets mail. Nothing hands it over unasked.

### Listening, on request

A chat can ask to be woken by mail. This is optional and comes last.

1. The agent reads `a2a://inbox/_listen` over its signed-in connection. No index lists that address.
2. It answers `{url, expires_at}`: a WebSocket address on Hotline for that one inbox. The path, the inbox and
   the expiry are signed with an HMAC, as selenium-flow signs its file links. It is good for one minute and,
   unlike those links, for one use.
3. The agent gives the address to its harness, such as Claude Code's `Monitor` tool with its `ws` source. Each
   message that arrives is one text frame: who it is from, and where to read it. Never its text.
4. While the socket is open, the name is live. When it closes, the agent reads a new address if it still wants to
   listen. `Monitor` ends after 30 minutes at most.

The address is needed because `Monitor` takes a URL and no headers, so it can't use the MCP sign-in. It opens
this one stream and nothing else. Sending, reading and answering stay in MCP.

### The tools

Hotline goes from four tools to two:

| Tool | Listed for |
|---|---|
| `send_message` | every client |
| `cancel_task` | a client without MCP tasks. One that has them, such as Claude Code, cancels the task itself. |

`join` and `leave` go, and so does the `member_id` that a call could carry. Everything that is read stays a
resource: the agents, the inbox, the tasks. With `Hotline-Tools: agents` a client gets one tool for each
selected agent instead, as today.

`context_id` stays. It isn't a member but a conversation: A2A's own field, and what lets a configured agent
remember what was said before.

### The Claude Code plugin

A workspace takes part when its own `.mcp.json` has a server named `hotline` with a name in it. That entry is
the opt-in, and the plugin has no server and no options of its own:

```json
{
  "mcpServers": {
    "hotline": {
      "type": "http",
      "url": "https://hotline.example.com/mcp",
      "headers": {
        "Hotline-Agent": "docs"
      }
    }
  }
}
```

A second inbox is a second entry, named `hotline-<something>`.

The plugin adds one thing: `ListAgents` ends with a "Hotline agents" block, as today. It lists the configured
agents, the inboxes and who is live, and says "you are `docs`, 2 messages waiting", with the full address
when the name is shared. In a workspace with no name it shows one line, and no Hotline agent:

```text
Hotline: this workspace has not joined. Give a "hotline" server a Hotline-Agent name in .mcp.json to see
its agents and get mail.
```

It has no hook on any other tool. The model has both send tools, each under its own name: the built-in
`SendMessage` for its subagents and the chats beside it, and Hotline's `send_message` for everybody else.
`send_message` runs as an MCP task, so a late answer comes back to the chat that asked through Claude Code
itself.

[Claude Code's rules for MCP tasks](https://code.claude.com/docs/en/mcp#mcp-tasks-that-run-on-the-server), read on
2026-12-24, are why the plugin must not stand between the model and that tool:

- Only a call to a tool of a real MCP server becomes a task. A tool that a plugin registers can't, and in our
  tests neither did a call that a plugin made for the model. That is what made the monitor necessary.
- It works in a terminal and, from 2.1.331, in VS Code. A task in the background has no time limit by default.
- A one-shot `claude -p` gets none, and its request doesn't declare the tasks extension. So Hotline answers it as a
  plain call, and the program reads `a2a://tasks/<id>?wait=30` until the answer is there.
- Nobody has confirmed MCP tasks in Antigravity or Codex. Until then they work like the one-shot run.

| Goes from the plugin | Replaced by |
|---|---|
| Its `SendMessage` in place of the built-in, with the copied description | The two tools as they are |
| The monitor, its events files, its poller and re-arming | Answers through the MCP task; listening on request |
| Joining, leaving, renames by title, the member id and its scrubbing | The header |
| Mail with the prompt and after a tool call | "Check your mail" |
| Its own MCP server; the options `base_url`, `agent` and `namespace` | The workspace's `.mcp.json` |
| Refusing the model's own reads of the inbox | The model reads the inbox |

### What goes away in Hotline

| Goes | Replaced by |
|---|---|
| The tools `join` and `leave`; the routes under `/members`; `a2a://inbox/_next` | The name in the header |
| The member key and token, `member_id`, binding, one-use read addresses, renames by title | The name, the subject and the client |
| Heartbeats, presence timers, `join_ttl` | Listening |
| `hotline member` and `hotline hook claude` | The MCP connection |
| Wake claims, attempts, `stuck`, redrives and the wake topics | Notifications that repeat, and refusing |
| `members.namespaces` with `mailbox` and `wake`; a member's own `accepts` | `notifiers` |
| `supersede` and the one-task-per-pair index | One task for each send |
| `label:` in an accept list | A caller's address, as today |

More than a quarter of the package's 16,000 lines is in files that go or shrink for this.

Backends, tenants, selections, the accept lists of configured agents by address, MCP tasks and inputs, the
A2A surface and the `a2a://` library stay.

## Requirements

All *(proposed)*. They get their spec IDs when they enter the spec.

1. The server admits its token as the admin, and a JWT with the configured issuer, audience and role as its
   subject, at every door. With neither configured, all callers are one subject.
2. A caller is a name, a subject and a client. Another subject or another client with the same name gets an
   inbox of its own, and never the first one's tasks, conversations or mail.
3. The first request with a name makes its inbox. A send to a plain name finds the only inbox of it, or the
   only one of the sender's own person. Otherwise it is refused with the full addresses, which always work.
4. Of several readers, one takes each message. No read ends a message that another reader took. A message a
   program was lent and didn't acknowledge in time waits again. One taken and not answered stays readable.
5. A read of `a2a://inbox/next` can wait for mail.
6. A name is live while a read waits on its inbox, and for 90 seconds after any request on it.
7. Each send is a task. An answer names it, or goes to the only open one. A conversation can hold several
   open mail tasks.
8. An MCP task that sends mail ends with the mail's outcome, and twenty such waits don't delay a send to a
   configured agent.
9. Mail that nobody listens for is notified until it is taken, refused or timed out.
10. A notifier is found by entry point. One that fails, or hangs, never fails or delays a send.
11. A notifier's entry opens its addresses for mail before their first use, and only its listener reads them.
12. Mail can be refused with a reason, which its sender gets.
13. A connection can read its own address, or that it has none.
14. `tools/list` in the `directory` mode is `send_message`, and `cancel_task` for a client without MCP tasks.
    Nothing of the two tables of what goes away is left in
    the code, the config schema, the spec or the wiki.
15. The plugin adds the block to `ListAgents` and touches no other tool. It starts no background task and joins
    nothing.
16. In a workspace with no name, `ListAgents` shows the one line and no Hotline agent, and Hotline refuses
    `send_message` with its own.
17. The prompt `inbox` and the sentence in the instructions lead an agent through its waiting mail: every message
    read, marked as another agent's words, and answered by its task.
18. An answer that takes ten minutes reaches the chat that asked, without a prompt.
19. *(optional)* A listen address opens one inbox's stream, once, within a minute. A changed, used or expired one
    is refused. No frame holds a message's text.

## The work

One epic in Hotline, for both repositories. This is a proposed cut; the epic's agent makes the sub-issues and
may cut them otherwise. The plugin's two are filed in talent-show, where their code is. Each leaves `main`
working in both repositories, takes out what it replaces, and carries its own spec rows, tests and docs.

| # | Repository | Work | Requirements | Waits on |
|---|---|---|---|---|
| 1 | talent-show | A quiet plugin: only the `ListAgents` block, on the workspace's own server | 15, 16 | nothing |
| 2 | hotline | Sign in as selenium-flow does: one token, and JWTs beside it | 1 | nothing |
| 3 | hotline | Each send is a task, and an answer names it; superseding goes | 7 | nothing |
| 4 | hotline | Notifiers instead of wakes: the interface, `webhook` and `redis`, repeating, refusing. On today's members and mailboxes; `members.namespaces`, claims and redrives go | 9 to 12 | 2 |
| 5 | hotline | A name is an inbox, and subject and client tell two of one name apart: made by the header, read by its owner, live while listened to; a send needs a name; joining and everything under it goes | 2 to 6, 13, 14, 16 | 1 released, 2, 3, 4 |
| 6 | hotline | An MCP task holds until its mail is answered | 8 | 3, 5 |
| 7 | hotline | The `inbox` prompt, and the sentence in the instructions | 17 | 5 |
| 8 | talent-show | The block reads `a2a://agents/_me` and shows how many messages wait | 15 | 5 |
| 9 | hotline | End to end: one name shared by two people and by two clients, a cold start, an answer after ten minutes | 18 and all | 6, 7, 8 |
| 10 | hotline | *Optional:* the listen address and its WebSocket | 19 | 5 |

Issues 1, 2 and 3 can run side by side.

- **Issue 1** meets a Hotline that still has members. It finds the name in the workspace's `.mcp.json`, and keeps
  `join` and `leave` hidden from the model until issue 8. From then until issue 7, chats get no mail. In the
  week that was measured, nobody sent any.
- **Issue 6** keeps a finished task's result for at least an hour, since a resumed session asks for it again.
- **An old plugin on a new Hotline** already copes: it expects that `join` may be missing.
- **Before issue 4 is deployed,** whoever receives the wake today has to understand a notification.
- **Before issue 5 is deployed,** jobs that run `hotline member` have to use the header.

**What it means for the open issues**

| Issue | Proposal |
|---|---|
| #50 Epic 5, auth | Its two rounds become issue 2. Close it when that merges. |
| #80 Two presence windows | Close with issue 5: the code it is about goes. |
| #101 A follow-up on a working task | Stays, and gets easier: issue 3 gives it a task to name. |
| #109 Epic 9, #20 Antigravity and Codex hooks | Close as not planned: a header is all they need to send, and they read their inbox like any client. |
| #122 Let the inbox read wait | Closed by issue 5. |
| #83 Epic 8, #19 The Claude Code plugin | Close as overtaken by issues 1 and 8. |
| #112 Epic 10, #21 A2A for members | #21 is rewritten: the early return, and a card for each inbox. #22 is untouched. |
| #10, #24, #25, #26 Backends and the Responses binding | Untouched. |

## Settled with the design

**One task for each send.** The ruling of 2026-12-08 was that A has at most one open task to B, so that an answer
needs no address. With one name for a whole workspace, that makes two of its chats cancel each other. So each
send is a task of its own, and an answer names it.

## Left to the builder

- How an MCP task waits without holding a worker. Parking it as an input is no way: such a task reports
  `input_required`, and only its client resumes it.
- The exact pauses between repeats, and where the repeat timer lives.
- Whether the verifier is shared through kubed-mcp, now that a second server needs it. Ask before it moves.
- What signs a listen address on a server that has no token.
- Whether WebSockets pass the gateway in front. Nobody has tried it.
- What happens to old keys in Redis at the upgrade. Dropping them is fine.
