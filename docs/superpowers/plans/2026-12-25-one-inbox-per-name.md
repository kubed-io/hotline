# One inbox per name (epic plan)

> **History.** Written on 2026-12-25 for [epic #142](https://github.com/kubed-io/hotline/issues/142),
> from [the design](2026-12-24-one-inbox-per-name-design.md) and [the handoff](2026-12-25-one-inbox-per-name-handoff.md),
> brought up to the filed sub-issues on 2026-12-26, and to the merged ones on 2026-12-27. The spec carries
> no history. Its rows for this epic were written *(proposed)*, and the rows the epic removes *(to go)*, in
> the wiki's `superpowers/specs/` (Auth is a new area); each sub-issue drops the marks of the rows it
> builds. This plan holds the order and the decisions. Each sub-issue writes its own steps. Where this
> plan and the design differ, a decision below says why.

## Where we are

- The design is approved and its requirements are in the spec.
- Fifteen sub-issues are filed here and two in talent-show. Their order is below.
- The epic's agent stands in for Dr K on each: its spec, its plan and its pull request into `issue-142`.
  The two in talent-show merge there, by Dr K.
- Thirteen have merged into `issue-142`, and #155 is approved to merge. #156, the end-to-end tests, is
  the one left here.
  kubed-io/talent-show#68 has shipped, as version 0.5.0 of the plugin. kubed-io/talent-show#69
  waits for a Hotline release.
- No question waits for Dr K.
- What starts jobs is another agent's work. The notification (MAIL-37) is the contract with it.

## Decisions

- **Dr K's rulings of 2026-12-26.** Sign-in is `kubed-mcp`'s, from kubed-io/quick-mcp#258, and the
  token and OIDC each work alone (AUTH-1, CFG-17). The `redis` notifier (MAIL-40), `POST /inbox/take`
  and `/inbox/ack` (HTTP-5) and `Hotline-Labels` (MAIL-31) are *(not planned)*: a runner that must
  get its message is a backend (#147). The listen address is no longer optional (MCP-43). #101,
  #146 and #147 join the epic.
- **The plan's recommendations stand** on the questions Dr K left open: a `mail` section
  (CFG-20), one notification series per inbox that pauses while the name is live (MAIL-36), only
  requests on the inbox keep a name live (MAIL-30), an A2A caller's client is `a2a` (AUTH-4), and a
  full address's user part is the user name, else the `sub`, and `admin` for the admin (MAIL-24).
- **The design's issue 5 is three sub-issues.** "A name is its inbox" (#150) removes members and
  makes the inbox, liveness and the model's reads. "Who am I" (#151) adds `_me` and the roster's
  inboxes. "Two inboxes of one name" (#154) adds the person and the client.
- **The answer to an empty waiting room (MAIL-34) goes with the MCP task's hold (MCP-44, #152).**
  The members' old notices went with them in #150 and came back as MAIL-34. Nothing is deployed in
  between.
- **Notifiers come before sign-in.** Without sign-in every caller is the listener, so `listener`
  (CFG-19, MAIL-26) arrives with #154.
- **Labels go with members.** With `Hotline-Labels` dropped nothing carries a label, so #150 takes
  `label:` out of the grammar, `accepts`, `GET /agents` and the card (MCP-23, CFG-18, HTTP-2, DOM-1).
  Dr K ruled so on 2026-12-26: in a request's selection a `label:` item is refused as a bad item,
  and in a config's `accepts` or a notifier's `addresses` it fails the load (CFG-18, CFG-19), as
  every config mistake does. #150 drops MCP-23's Unsettled note.
- **The plugin keeps its own MCP server** (Dr K, 2026-12-26). kubed-io/talent-show#68 shipped as
  plugin 0.5.0 with one change from the design: the name comes from the plugin's option `agent`,
  which its own server sends as `Hotline-Agent`, not from a `hotline` entry in the workspace's
  `.mcp.json`. A text that tells a person where the name goes says "the server entry's
  `Hotline-Agent` header, or the plugin's `agent` option", never the workspace's `.mcp.json` alone.
  #150 fixes MAIL's use case that names `.mcp.json`, and MCP-41's refusal becomes: `This connection
  has not joined Hotline. Give its server entry a Hotline-Agent header, or the hotline plugin its
  agent option, with a name for this workspace, then reconnect.` The approved design is not edited.
- **The agent flow's runners send as `runner`** (kubed-io/talent-show#47): many turns at once, on
  many connections, with `send_message` and `cancel_task`, and nothing sends to them. Once a name is
  an inbox (#150) they all share the inbox `runner`. It must keep working with the header alone and
  no join: #150 tests concurrent sends under one name from several connections, each turn reaching
  its own task by `task_id`. The turns are one caller, so any of them may read or cancel another's
  task: accepted, as they are one deployment. #154 split them by subject and client without
  breaking them: a send needs only a name, and a turn's task belongs to the caller that sent it.
- **#152 builds on what works.** Dr K saw `send_message` run well as an MCP task in Claude Code; the
  hold until the answer starts from that path, not a new one.
- **The talent-show issues gate nothing here.** kubed-io/talent-show#68 is released already.
  kubed-io/talent-show#69 needs this epic released, so it comes last.
- **#101 is a reworded refusal** (Dr K, 2026-12-27). A follow-up on a working task is *(not
  planned)* in MCP-9: since #146 a message sent with the `context_id` is a task of its own, which
  waits its turn in the conversation. A message to a task that takes no input is refused with
  words that say so.
- **How an MCP task holds (#152).** A held send keeps one of 256 task workers until its task settles,
  and backend exchanges are capped apart from them (`hub.max_running_turns`), so holds never
  starve a configured agent. Every hub wait goes through one method, which a stop ends first, and
  which raises again a cancel that Python 3.11 lost below it (#177).
- **Two inboxes of one name (#154).** Every key is the caller's identity, its name with a hash of
  its subject and its client; the `sub` itself shows only in AUTH-7's sender and MAIL-24's user
  part. A full address names its inbox whether or not it is shown. Dr K ruled on 2026-12-27: a
  notifier's `listener` is a `sub`, never a user name, and `admin` means only the server token;
  the plain HTTP routes touch no inbox; an A2A answer on a plain route stays a `404` once the name
  is shared (A2A-7).
- **Listening (#155).** A listen address is a random 256-bit grant whose hash the store keeps for a
  minute and gives up once, so no key has to be made, shared or rotated, and it works with or
  without `auth.token`. A socket sends a count of what waits when it opens. It closes after an hour
  (Dr K, 2026-12-27), since the grant is its only check; a stop under uvicorn closes it with
  `1012`.
- **The inbox listing (#177)** shows up to 100 outcomes, then up to 100 messages, so outcomes
  never hide waiting mail.
- **The design's rollout notes apply to the deploy of the epic.** Before it is deployed:
  - whoever receives the wake today has to understand a notification (MAIL-37);
  - the kubed-runner hotline plugin drops `member_id` and `join`, and jobs that ran
    `hotline member` use the header;
  - the store is empty, or `store.prefix` is new (STA-1);
  - a gateway in front passes the bearer on (AUTH-2), and WebSockets, `wss` included, for
    `/inbox/listen/…` (HTTP-8);
  - OpenAI's events reach `/backends/{name}/events`, with a secret per backend (BCK-35);
  - with OIDC on, each notifier's `listener` is a `sub`, or `admin` (CFG-19).
- **Old Redis keys are dropped** at the upgrade, as the design allows (STA-1).

## The order

Each sub-issue leaves `issue-142` working, with its tests, its spec rows built (their *(proposed)*
marks dropped, the *(to go)* rows it removes deleted), the wiki pages it changes, `generated/` and
`AGENTS.md` up to date, and takes out what it replaces. Two that touch the same files never run
side by side. The epic's pull request is marked ready when all fifteen here have ended.

| # | Sub-issue | Spec | Starts after |
|---|---|---|---|
| 1 | #148 Each send is a task of its own, and an answer names it | MAIL-32 and MAIL-33 for mail, MCP-9's answer, STA-1's `open:` list in place of `pair:`; supersede goes; the instructions' Mail line and the inbox read's description say to answer with the `task_id` | nothing |
| 2 | kubed-io/talent-show#68 A quiet Hotline plugin | design R15, R16; done, as plugin 0.5.0, with its own server and its `agent` option | done |
| 3 | #149 Notifiers in place of wakes | MAIL-35 to MAIL-39, MAIL-41, HTTP-6, CFG-19 without `listener`, PKG-12, MAIL-9, MAIL-19, MAIL-20; the wake goes. On today's members: not live is no live presence, and a covered name has a box before use, as an `open` mailbox has | #148 (both change the mail) |
| 4 | #146 A second message in a busy conversation | MAIL-32 and MCP-9 for a configured agent | #148 (both change MCP-9) |
| 5a | #166 Hooks, the member CLI, the /members routes and labels go (the first part of #150, cut for size) | MBR-3, MBR-4, MBR-6, MBR-8 to MBR-15, MBR-17 to MBR-20 go; MCP-23's `label:` item, CFG-18, HTTP-2's `label=`, DOM-1's `labels` and MCP-7's labels key; `join`, `leave` and member mail keep working | #149 |
| 5 | #150 A name is its inbox: joining and members go | MAIL-23, MAIL-27 to MAIL-30, MCP-37 to MCP-39, MCP-41, A2A-18, CFG-20, MCP-23 without members; the MBR rows its first part leaves go; the notifiers switch from presence to liveness, and a covered name's box becomes its inbox | #148, #149, and its first part above |
| 6 | #147 Long-running answers: background mode for `openai_responses` | its own BCK rows, written in its spec | #146 (both change `openai_responses`; its task id in `metadata` helps) |
| 7 | #160 Know who is calling | AUTH-1, AUTH-2, AUTH-6, AUTH-7, CFG-17, DOM-8's `sender` | #150, and a release of quick-mcp with #258 |
| 8 | #151 Who am I, and the roster's inboxes | MCP-40, the inbox and its liveness in MCP-7, HTTP-2, DOM-1 and the card | #150 |
| 9 | #153 The inbox prompt and the instructions' sentence | MCP-42, MCP-20's sentence, MCP-21 | #150 |
| 10 | #152 `send_message` as an MCP task holds until the answer | MCP-44, MAIL-34 | #148, #150; its slow configured agent part after #147 |
| 11 | #101 A follow-up message on a working task | MCP-9's follow-up *(not planned)*, STA-6; the refusal points at a new task in the conversation | #146, #150, #152 (a queue from #146; #152 changes the same wait) |
| 12 | #154 Two inboxes of one name | AUTH-3 to AUTH-5 (an A2A caller's client is `a2a`), MAIL-24 to MAIL-26, CFG-19's `listener`, `Hotline-Client` | #151, #160 |
| 13 | #155 Listening on request | MCP-43, HTTP-8, MAIL-30's listen, AUTH-2's socket, MCP-21's Listening | #154, so the address is one client's inbox |
| 13a | #177 A held send notices a lost cancel, and outcomes never hide waiting mail | MCP-44's lost cancel, MAIL-34's hang-up, MCP-39's listing | #152, #154 |
| 14 | #156 End to end | design R14 and R18 | every other sub-issue here |
| 15 | kubed-io/talent-show#69 The block reads `a2a://agents/_me` | design R15, through the plugin's own server, whose name is its `agent` option | a Hotline release with #151 |

#160 is the one that can wait on something outside: if quick-mcp's release comes early, it can run
before #150 instead, as long as the two never run side by side (both rework `caller.py`).

## The open issues

- **Closed already,** on 2026-12-26: #50 and #157 (by #160), #80, #122, #109, #20 and #21 (by #150),
  #83 and #19 (by the two talent-show issues). Each stays as it is on `main` until this epic merges.
- **#22** is untouched (its epic, #112, is closed).
- **#10, #24, #25 and #26** are untouched.

## Questions for Dr K

None open.

## Left to the sub-issues

Each was settled in its sub-issue's spec, with the epic's agent; the rows say how.

- #146: what a queued task shows while it waits, what the queue does when the task ahead asks or
  fails, how "send at once" works with `previous_response_id`, and whether `metadata` is a setting.
- #147: how an event finds its task, a poll and an event that both bring the result, progress for
  a background job, and what proves an event genuine.
- #152: how the MCP task waits: a worker per hold, beside a cap on backend exchanges.
- #155: what signs a listen address (a stored grant, on any server). Whether WebSockets pass the
  gateway is a deploy check, above.
- #156: the end-to-end tests, and the CHANGELOG's "check your mail" wording left from #153.

## Log

- 2026-12-25: the spec rows and this plan, from the approved design.
- 2026-12-26: brought up to the filed sub-issues and Dr K's rulings: sign-in from `kubed-mcp`,
  `redis`, take and ack and labels dropped, listening required, #101, #146 and #147 added, and the
  open questions settled by the plan's recommendations.
- 2026-12-26: #148's questions settled: the pair's open tasks are a list, `open:<A>:<B>` (STA-1); the answer texts name `task_id` in #148; a send to a `to` that can take no new message, with several tasks open from it, is refused naming them (MAIL-33).
- 2026-12-26: #149's questions settled: repeats pause 30, 60, 120 and 240 s, then 300 s each (MAIL-36); each repeat is a one-shot Docket timer keyed by its series' id and number, and the series is a record in `hub/records.py` (STA-1); refusing removes the message from its box first (MAIL-35); `rejected` joins DOM-4.
- 2026-12-26: #148, #146 and #149 merged. #150 cut in two for size: "Hooks, the member CLI, the /members routes and labels go" first, then the inbox itself; Dr K filed the first part.
- 2026-12-27: #150, #166, #147, #160, #151, #153 and #152 merged. Dr K chose that #101 rewords its
  refusal, and the follow-up is *(not planned)*; #101 merged. #154 merged, with Dr K's rulings on
  the listener, the plain HTTP routes and A2A's plain route. #177 was cut from #152's review and
  merged. #155 was approved, with a stored grant, a count at open, an hour's end and uvicorn's `1012`.
  #156 is the last here.
