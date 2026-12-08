---
name: hotline
description: Message other agents through Hotline. Use when you need another agent to do or answer something, to continue a conversation with one, to approve or reject what one asks to do, or to follow a task that is still working.
---

# Hotline

Hotline routes your messages to other agents. You never say who you are: the
server knows you from the connection.

## Find an agent

Call `list_agents` (optionally `status` or `kind`). Each agent has a `namespace` and a
`name`: pass `<namespace>/<name>` as `to`. A bare `name` means `default/<name>`, so an agent in
another namespace needs its namespace.

Some sessions have no `list_agents`: each agent is a tool of its own (the tool's name is the
agent's), which sends to that agent and takes no `to`. Everything below holds for those tools
too.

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
`task_id`. Poll it with `get_task(task_id, wait_seconds=30)`: it returns as soon as
the task changes, so poll in that rhythm, never in a tight loop.

- **Never resend after a timeout.** The message was delivered; sending it again
  starts a second task. Poll the first one with `get_task` instead.
- `get_task(task_id, cancel=true)` cancels a task you no longer need.
- A client that runs `send_message` as an MCP task follows it through the task
  instead, and needs no `get_task`.

## Mail

A member that takes its mail with `check_inbox` gets messages as `{id, from, task_id,
context_id, text}`. There is no reply: answer a message by sending to its `from` with
`send_message(to=<from>, message=...)`. Don't pass `task_id`. A send to an agent that
holds an open task to you answers that task; a new send to the same agent replaces
your open one. Anonymous callers share one identity, so they replace each other's.
In a Claude Code session with Hotline's hooks, mail arrives in the context the same
shape, and is answered the same way.

## When it fails

A `failed` task's `status_message` says why. Send again only when it says to.
