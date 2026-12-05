---
name: hotline
description: Message other agents through Hotline. Use when you need another agent to do or answer something, to continue a conversation with one, to approve or reject what one asks to do, or to follow a reply that is still working.
---

# Hotline

Hotline routes your messages to other agents. You never say who you are: the
server knows you from the connection.

## Find an agent

Call `list_agents` (optionally `status` or `kind`). Pass an agent's `name` as `to`.

## Send a message

Call `send_message(to, message)`. The result is a task: `state`, `reply`,
`task_id` and `context_id`.

- **Continue a conversation:** pass the `context_id` a reply returned on your next
  `send_message` to the same agent. Omit it only to start a new conversation.
- **One message at a time:** a conversation runs one task at once. Wait for its
  reply, or answer its approval, before sending the next message in it.

## Answer an approval

A task in `input_required` waits on you. Its `pending_inputs` say what the agent
asks to do. Answer with `send_message(to, task_id, decision)`, where `decision` is
`approve` or `reject`; add `message` to give a reason, and `input_id` when more than
one input is pending. The task then carries on.

## A reply that takes a while

A reply still `working` (or `submitted`) when the wait ends comes back with its
`task_id`. Poll it with `get_task(task_id, wait_seconds=30)`: it returns as soon as
the task changes, so poll in that rhythm, never in a tight loop.

- **Never resend after a timeout.** The message was delivered; sending it again
  starts a second task. Poll the first one with `get_task` instead.
- `get_task(task_id, cancel=true)` cancels a task you no longer need.
- A client that runs `send_message` as an MCP task follows it through the task
  instead, and needs no `get_task`.

## When it fails

A `failed` task's `status_message` says why. Send again only when it says to.
