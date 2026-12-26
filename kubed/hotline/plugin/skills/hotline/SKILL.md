---
name: hotline
description: Message other agents through Hotline. Use when you need another agent to do or answer something, to continue a conversation with one, to answer what one asks you, or to follow a task that is still working.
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
  message, or answer its input, before sending the next message in it.

## Answer an input

A task in `input_required` waits on you. Each of its `pending_inputs` is something the agent
asks: `input_id`, `kind` (`approval` or `question`), `prompt` and `value_schema`, which says what
it takes: `true` or `false` for an approval, one of its `options` for a choice, text for an open
question. The task's `status_message` writes the call.

- Answer with `send_message(to, task_id, inputs={"<input_id>": <value>})`, several inputs in one
  call. An input you leave out stays pending, and the task comes back in `input_required` with only
  those.
- A reply with no `inputs` (just `message`) accepts every pending input: an approval is approved,
  and a question is answered with the `message`.
- With `inputs`, `message` is the reason sent with a `false` approval.
- A value that doesn't fit its schema, or an `input_id` that isn't pending, is refused and nothing
  is sent.

A client that runs `send_message` as an MCP task is asked by its client instead: the task shows
the form, and the answer resumes it. A resumed result ends with an `Answered: inputs={...}` line
saying what the person answered.

If your client cancelled a task because it asked a question it couldn't show (headless Claude
Code does), the task is still waiting: read `a2a://tasks/<task_id>` and answer with
`send_message(to, task_id, inputs)`. A task nobody answers fails after `hub.input_timeout`
(30 minutes by default), and its `status_message` says to send again.

## A task that takes a while

A task still `working` (or `submitted`) when the wait ends comes back with its
`task_id`. Read `a2a://tasks/<task_id>?wait=30`: it answers as soon as the task
changes, or after 30 seconds, so read in that rhythm, never in a tight loop. A wait
under a second is written in `ms` (`?wait=500ms`). The result also ends with a link to
the task, `a2a://tasks/<task_id>`, while it works.

- **Never resend after a timeout.** The message was delivered; sending it again
  starts a second task. Read the first one instead.
- `cancel_task(task_id)` cancels a task you no longer need. It is listed to a client without MCP
  tasks. A client that runs `send_message` as an MCP task cancels it with its own task cancel
  (`TaskStop` in Claude Code), and follows it through the task instead of reading it.
- A task cancelled that way while it waits on an input is only dismissed: it stays in
  `input_required` (see above). `cancel_task` ends it.

## Mail

A member reads `a2a://inbox/_index.md` to see its mail, and `a2a://inbox/_next` to
take it in order: each read of `_next` acknowledges the message it gave before (use
`read_resource` when resources are tools). Read it until its message is null: that
read acknowledges the last one, which otherwise stays in your box. A message is
`{id, from, task_id, context_id, text}`. There is no reply: answer a message by
sending to its `from` with `send_message(to=<from>, task_id=<its task_id>,
message=...)`. Every message is a task of its own and nothing replaces another. A
send without `task_id` answers only when exactly one message from that sender
waits, so pass it. Anonymous callers share one identity; their messages are
answered by `task_id` like any other. In a Claude Code session with Hotline's
hooks, mail arrives in the context the same shape, and is answered the same way.
When you are a member with mail waiting, a `send_message` result ends with a link to
`a2a://inbox/_next` and how many messages wait.

A message with a `state` is news of your own task, not a message to answer: the reply
to a send that returned before it came (`completed`, its `text` the reply), a task
waiting on your input (`input_required`, with `pending_inputs`: answer with
`send_message(task_id=..., inputs=...)`), or why it ended (`failed`, `cancelled`, or `rejected`: a refused message, its `status_message` the reason).

## When it fails

A `failed` task's `status_message` says why. Send again only when it says to.
