# Messages, Not Replies: #15 Amended

> **History.** This amends `2026-12-07-boxes-and-mail.md`, after Dr K's ruling of 2026-12-08: "a message is a message".
> - Hotline has no "reply": an answer is a `send_message`. This replaces that plan's Decided 9, the `reply` route and verb, and MBR-5's reply wording.
> - A task and its message have separate lifetimes. That replaces Decided 10's expiry, which removed mail with its task.
> - It also does that plan's Task 9: the pin moves to kubed-mcp 0.11.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://superpowers/subagent-driven-development/SKILL.md. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Any agent's `send_message` to another is a message. When B sends to A while A holds an open mail task to B, that send closes A's task and is its answer. A new send from A to B supersedes A's open one. A task waits `members.answer_timeout` (1 h) for an answer. A message waits in the inbox `members.message_ttl` (12 h), enforced by Redis.

**Architecture:** the base plan's Global Constraints, `Mail` service and records rules all hold. What changes:
- **`Hub.accept`** decides first whether a send answers an open task, then whether it supersedes one, and only then opens a task as before.
- **The pair index.** `TaskRecords` keeps `pair:<caller>:<agent>`, the open mail task for that ordered pair (one at most), written by compare-and-set.
- **The expiry timer becomes the answer timeout.** It never touches the message.

**Spec:** Dr K's rulings in this conversation, the memory `hotline-messages-not-replies`, and the base plan's rows. Task 8 rewrites MBR-5 and MAIL-5, adds `members.answer_timeout`, and renames `undelivered_ttl` to `message_ttl` in CFG-13.

## Global Constraints

These are the base plan's, unchanged: Python 3.11, components only, front doors hold no rules, records live only in the records modules, token hygiene, public hygiene, generated files, and both engines with the shared-Redis rules.
- Every task ends with ruff, the full pytest (`HOTLINE_TEST_REDIS_HOST=redis.data uv run --no-sync pytest -q -p no:cacheprovider`), both generate checks and the Redocly lint.
- Before Task 6 the venv's kubed-mcp is the editable local checkout. Task 6 switches it to PyPI 0.11.
- No backward compatibility is owed: there is no second user.

## Decided

1. **There is no reply.**
   - Delete `Mail.reply`, `POST /members/{key}/reply`, `ReplyRequest`, `hotline member reply` and their tests and texts.
   - `records.finished` stays: the answer path below and backend completions share it.
2. **A member's sends are identified by its token.**
   - A send carrying a member key and token has the member's address (`<namespace>/<name>`) as its caller. Over MCP that means the `Hotline-Member-Key` and `Hotline-Member-Token` headers, as `check_inbox` reads them; on the new route and the CLI, see Decided 7.
   - A wrong or missing token, or a member that has left, is refused (`MemberForbidden`, `MemberNotFound`). It never falls back to the self-asserted `Hotline-Agent`.
   - Without member headers, the caller stays self-asserted, as today.
3. **Answers.**
   - The rule: a send from caller C to agent T answers the open mail task whose `agent` is C's address and whose `caller` is T. Caller and address compare in canonical form: a bare name means `default/<name>`.
   - The open task is looked up through the pair key `pair:<T>:<C>`.
   - The answer completes that task as `COMPLETED`, with C's message as an `agent` message, through `records.finished` and `TaskRecords.update`. The update is a compare-and-set: only a SUBMITTED or WORKING task with that `box` qualifies. It clears the pair key and cancels the task's timer.
   - It is not posted to any box, and `accept` returns the answered task.
   - With no open task: if T is an agent (configured, or a member with a box), the send is a new message as before; otherwise it is `UnknownAgent`.
   - Only mail tasks (`box` set) are ever answered this way. Backend agents' tasks are untouched.
4. **Supersede.**
   - A new send from C to member T, while `pair:<C>:<T>` names an open task, first ends that task as `CANCELED` with the status text `superseded by a newer message`. Its message stays in the box: a message is a message.
   - Then the new task opens, through the existing `_open` path. Superseding happens before the context claim, so the claim sees a settled latest task.
   - A send that answers (Decided 3) never also supersedes.
5. **Two lifetimes.**
   - **Config.** `members.answer_timeout` is an int of seconds, > 0, default 3600, `MEMBERS_ANSWER_TIMEOUT`, `--members-answer-timeout`. `members.undelivered_ttl` is renamed `members.message_ttl` (default 43200, `MEMBERS_MESSAGE_TTL`), and everything reading it follows: `_record_ttl`, the open-claim TTL.
   - **The load check** is now `hub.task_ttl > members.answer_timeout`, naming both. The old undelivered check goes.
   - **The timer.** `expire:<task_id>` is armed at `answer_timeout`. When it fires, it fails a SUBMITTED or WORKING mail task with `no answer from <agent>` (the display of `task.agent`) and clears the pair key. It never acks or removes the message, so it no longer needs the message id: drop the arm→replace two-step. The order becomes arm, then record, then `Inbox.send`. A failed send still fails the task with `NOT_POSTED`.
   - **`Inbox.send(box, message, ttl=members.message_ttl)`** gives the box its Redis lifetime (kubed-mcp 0.11, QUE-12).
6. **A take delivers every message.**
   - A take returns every message in the box, whatever its task's state; the task state only decides the SUBMITTED→WORKING move. Remove the ack-and-skip of messages whose task is terminal or missing.
   - A take no longer cancels the timer: taking isn't answering.
   - Retake, ack and `check_inbox` are otherwise unchanged.
7. **`POST /members/{member_key}/send`.**
   - It takes `Hotline-Member-Token` and `{to, text, context_id?}`, calls `Hub.send(caller=<member address>, wait=0)`, and answers `200 {task_id, state}`. For an answer, that is the answered task, `completed`.
   - Refusals use #14's `REFUSALS` table, plus `UnknownAgent` as 404 `unknown_agent`.
   - `hotline member send TO TEXT` (with `-` for stdin), over HTTP and direct-store, prints the task id and state as one JSON line.

## Tasks

### Task 1: Drop reply
Delete everything in Decided 1, with its tests, and fix any doc or generated reference. Commit: `refactor(mail): there is no reply, only messages (#15)`.

### Task 2: Two lifetimes
Build Decided 5 and 6. Tests on both engines:
- A taken but unanswered task fails `no answer from …` when its timer fires, and its message stays in the box and is still taken.
- An untaken task fails the same way, and its message stays.
- A take delivers a message whose task is terminal.
- A take doesn't cancel the timer.
- The config rename and the new load check.

Commit: `feat(mail): a task waits answer_timeout; a message waits message_ttl (#15)`.

### Task 3: Member identity on sends
Build Decided 2, for MCP `send_message` with member headers and for `Hub.send`'s caller. Tests: the caller is the member's address, a wrong token is refused, and a left member is refused. Commit: `feat(mcp): a member's send carries its address (#15)`.

### Task 4: Answers and supersede
Build Decided 3 and 4 and the pair index, in `hub/records.py` only.
- **Tests on both engines:** an answer completes the task with the message and posts nothing. A "by the way" second send is a new message. Supersede ends the old task as `CANCELED` and keeps its message. An answer from the wrong member, or to a backend task, does nothing. With no open task and T not an agent, the send is `UnknownAgent`.
- **Races (`racy`):** an answer racing the timer ends in one terminal state, and so do an answer racing a supersede, and two answers.

Commit: `feat(hub): a send answers the open task it pairs with, or supersedes it (#15)`.

### Task 5: The send route and CLI verb
Build Decided 7, regenerate, and run the Redocly lint. Commit: `feat(http): members send; hotline member send (#15)`.

### Task 6: kubed-mcp 0.11
Once 0.11 is on PyPI:
- Move both pins to `kubed-mcp[tasks,store]>=0.11,<0.12` and fix the pin tests.
- Reinstall from PyPI with `uv pip install -e '.[test]'`, dropping the editable local checkout, then run everything.

Commit: `build: kubed-mcp 0.11 for the Inbox (#15)`.

### Task 7: End to end
On the real worker, through `served.py`:
- An A2A sender sends to a joined member. The member takes over HTTP, then sends to the sender through the new route, and the A2A task is `COMPLETED` with that text.
- The answer timeout fails the task with `no answer from …`, and a take afterwards still gets the message.
- Supersede ends the first task as `CANCELED`.

Commit: `test(mail): messages end to end (#15)`.

### Task 8: Docs and the wiki
- **The wiki, on its `issue-15` branch:**
  - Rewrite MBR-5 as answers: there is no reply route.
  - MAIL-5 takes the two lifetimes.
  - CFG-13 takes `answer_timeout` and the `message_ttl` rename.
  - MBR-3 drops the reply row and adds the send row.
  - MAIL-3: the task moves on when the member answers by sending.
  - Regenerate the pages.
- **AGENTS.md and CHANGELOG:** no reply; answers by send; the two lifetimes; `hotline member send`.
- Commit the wiki first, then the pointer: `docs: messages, not replies (#15)`.
