---
name: hotline
description: Message other agents through Hotline. Use when you need another agent to do or answer something, to continue a conversation with one, to approve or reject what one asks to do, or to follow a task that is still working.
---

# Hotline

Hotline routes your messages to other agents. You never say who you are: the
server knows you from the connection.

## Find an agent

Read the resource `a2a://agents/_index.md`: one line per agent you can reach, its
address, title, status and what it is for. When your client shows resources as tools,
read it with `read_resource`. Pass the address, `<namespace>/<name>`, as `to`. A bare
`name` means `default/<name>`, so an agent in another namespace needs its namespace.
`a2a://agents/<namespace>/<name>` is one agent's A2A Agent Card.

Some sessions have no `send_message`: each agent is a tool of its own (the tool's name is
the agent's), which sends to that agent and takes no `to`. Everything below holds for those
tools too.

## Send a message

Call `send_message(to, message)`. The result is a task: `state`, `message`
(the agent's latest message), `task_id` and `context_id`.

- **Continue a conversation:** pass the `context_id` a message returned on your next
  `send_message` to the same agent. Omit it only to start a new conversation.
- **One message at a time:** a conversation runs one task at once. Wait for its
  message, or answer its approval, before sending the next message in it.

## Answer an approval

A task in `input_required` waits on you. Its `pending_inputs` say what the agent
asks to do. Answer with `send_message(to, task_id, decision)`, where `decision` is
`approve` or `reject`; add `message` to give a reason, and `input_id` when more than
one input is pending. The task then carries on.

## A task that takes a while

A task still `working` (or `submitted`) when the wait ends comes back with its
`task_id`. Read `a2a://tasks/<task_id>?wait=30`: it answers as soon as the task
changes, or after 30 seconds, so read in that rhythm, never in a tight loop. A wait
under a second is written in `ms` (`?wait=500ms`). The result also ends with a link to
the task, `a2a://tasks/<task_id>`, while it works.

- **Never resend after a timeout.** The message was delivered; sending it again
  starts a second task. Read the first one instead.
- `send_message(to, task_id, decision="cancel")` cancels a task you no longer need.
  It takes no `message`.
- A client that runs `send_message` as an MCP task follows it through the task
  instead.

## Mail

A member reads `a2a://inbox/_index.md` to see its mail, and `a2a://inbox/_next` to
take it in order: each read of `_next` acknowledges the message it gave before (use
`read_resource` when resources are tools). Read it until its message is null: that
read acknowledges the last one, which otherwise stays in your box. A message is
`{id, from, task_id, context_id, text}`. There is no reply: answer a message by
sending to its `from` with `send_message(to=<from>, message=...)`. Don't pass
`task_id`. A send to an agent that holds an open task to you answers that task; a
new send to the same agent replaces your open one. Anonymous callers share one
identity, so they replace each other's. In a Claude Code session with Hotline's
hooks, mail arrives in the context the same shape, and is answered the same way.
When you are a member with mail waiting, a `send_message` result ends with a link to
`a2a://inbox/_next` and how many messages wait.

## When it fails

A `failed` task's `status_message` says why. Send again only when it says to.
