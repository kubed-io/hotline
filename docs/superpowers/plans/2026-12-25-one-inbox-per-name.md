# One inbox per name (epic plan)

> **History.** Written on 2026-12-25 for [epic #142](https://github.com/kubed-io/hotline/issues/142),
> from [the design](2026-12-24-one-inbox-per-name-design.md) and [the handoff](2026-12-25-one-inbox-per-name-handoff.md).
> The spec carries no history. Its rows for this epic are *(proposed)*, and the rows the epic removes are
> *(to go)*, in the wiki's `superpowers/specs/` (Auth is a new area). This plan holds the order and the
> decisions. Each sub-issue writes its own steps. Where this plan and the design differ, the design wins,
> except where a decision below says otherwise and why.

## Where we are

- The design is approved, and its requirements are in the spec. Nothing is built.
- The work is cut into ten sub-issues here and two in
  [talent-show](https://github.com/kubed-io/talent-show/tree/main/plugins/hotline), in six waves.
- Seven questions wait for Dr K (below). None of them blocks wave 1.
- What starts jobs is another agent's work. The notification (MAIL-37) is the contract with it.

## Decisions

- **The design's issue 5 is cut in two.** "A name is its inbox" removes members and makes the
  inbox, liveness and the model's reads. "Programs, labels and who am I" adds the program's take and
  ack, the roster's inboxes and `_me`. As one issue it would be well over ten tasks and fifteen
  turns. Presence and liveness change in the same sub-issue, so the notifiers never lose their
  trigger.
- **The answer to an empty waiting room (MAIL-34) goes with the MCP task's hold (MCP-44).**
  "Nobody waits any more" is the hold's other side, and both change `deliver` and the hub's wait.
  So the notices of MAIL-22 go with members and come back as MAIL-34 two waves later. Nothing is
  deployed in between.
- **Subject and client come after the inbox, not with it.** "Two inboxes of one name" needs the
  inbox, and changes the roster's display, so it follows "Programs, labels and who am I", which
  changes that display too.
- **The talent-show issues gate no wave here.** That repository's pull requests merge on their own,
  so nothing here waits for them. The design's "issue 5 waits on issue 1 released" becomes a
  rule for deploying: release the quiet plugin before this epic's Hotline is deployed. The plugin's
  `_me` block needs this epic released, so it comes last.
- **The end-to-end test covers Hotline only.** R15 and R16's block are tested in talent-show.
- **The design's rollout notes apply to the deploy of the epic,** not to its sub-issues. Before
  it is deployed, whoever receives the wake today has to understand a notification (MAIL-37), and
  jobs that run `hotline member` have to use the header.
- **Sign-in is selenium-flow's.** `oidc` needs `auth.token`, and the issuer, audience and JWKS
  address are set together (CFG-17), as selenium-flow's `oidc_problem` rules.
- **Old Redis keys are dropped** at the upgrade, as the design allows: nothing reads them (STA-1).

## The waves

Tick a wave when the one before it has merged into `issue-142`. Each sub-issue leaves that branch
working, with its tests, its spec rows built (their *(proposed)* marks dropped, the *(to go)* rows
it removes deleted), the wiki pages it changes, `generated/` and `AGENTS.md`'s invariants up to
date, and takes out what it replaces.

### Wave 1

**A quiet Hotline plugin** (talent-show). Only the `ListAgents` block, on the workspace's own
`hotline` server. No hooks on other tools, no server of its own, no options, no background task. It
finds the name in `.mcp.json`, shows the no-name line, and hides `join` and `leave` from the model
while a Hotline still lists them. It also brings the kubed-harness skill's
`providers/claude/references/mcp.md` up to the MCP task rules the design quotes. Design R15, R16.
It and the `_me` block of wave 6 together overtake #83 and #19: close them when both have merged.

**Sign in with the server token and OIDC JWTs.** AUTH-1, AUTH-2, AUTH-6 (its sending and
reading), CFG-17. Every door, `/health` open, stdio unauthenticated. The caller gains a subject;
the scoping by it is "Two inboxes of one name". Overtakes #50.

**Each send is a task, and an answer names it.** MAIL-32, MAIL-33, MCP-9's mail note, TNT-14's
answer, MAIL-16 without supersede. On today's boxes, whose messages already carry their `task_id`.
`supersede` and the `pair:` index go (MAIL-3's and MBR-5's parts, STA-1's key). #101 stays open,
and gets a task to name.

### Wave 2

**Notifiers in place of wakes.** Needs sign-in (a `listener` is a subject). MAIL-35 to MAIL-41,
MAIL-9, MAIL-19, MAIL-20, HTTP-6, CFG-19, PKG-12. The `Notifier` interface and its entry-point
group, `webhook` and `redis`, repeats, `POST /inbox/refuse`. Built on today's members: "not live"
is "no live presence", noticed as now by a join, a leave and the `lapse:` timer, and a covered name
takes the place of a `mailbox: open` namespace. It removes the wake: MAIL-8, MAIL-10, MAIL-17,
MAIL-18, the wake half of MAIL-7, MAIL-21's `stuck:` and `hook:` timers, MAIL-4's `open`, the
namespaces' `wake` and `mailbox` (CFG-13), CFG-3's wake `url`, the wake keys and topics (STA-1), and
the wake in `GET /agents`, in `a2a://agents` and in the card's proposed `params` (HTTP-2, MCP-7,
A2A-19). Presence, `lapse:` and `registered` boxes stay until the next wave.

### Wave 3

**A name is its inbox: joining and members go.** Needs "Each send is a task" and the notifiers.
MAIL-23, MAIL-27, MAIL-28's model half, MAIL-29, MAIL-30, MCP-37 (the name), MCP-38, MCP-39,
MCP-41, CFG-18, CFG-20, MCP-4, MCP-6, MCP-23's inboxes, MCP-20 and MCP-21 without the member's
lines, MAIL-14. The notifiers switch from presence to liveness. It removes every MBR row, MAIL-3,
the rest of MAIL-4 and MAIL-7, MAIL-5, MAIL-6, MAIL-21's `lapse:`, MAIL-22, the member parts of
MAIL-1 and MAIL-15, MCP-1's member headers, MCP-2, MCP-3, MCP-32, MCP-34, MCP-36, MCP-33's inbox
link, the member parts of MCP-19, MCP-23, MCP-29 and TNT-4, CFG-9's `join`/`leave` rule, CFG-13,
TNT-7, TNT-12's member and label parts, A2A-19, DOM-8's `notice` and `told`, HTTP-3's `/members`,
and every member, presence, grant and name key of STA-1. Out go `join`, `leave`, `member_id`,
`/members`, `hotline member`, `hotline hook claude`, `workspace.py` and their rows in `AGENTS.md`'s
layout and invariants, and the wiki's Members-and-Mail page, which becomes the page on inboxes.
Overtakes #80 and #122. #109 and #20 close as not planned.

### Wave 4

**Programs, labels and who am I.** Needs "A name is its inbox". HTTP-5, MAIL-28's program half,
MAIL-31, MCP-40, the inbox in MCP-7, HTTP-2, DOM-1 and A2A-5's card (A2A-18's note).

**An MCP task that sends mail holds until its outcome.** Needs "Each send is a task" and "A name is
its inbox". MCP-44 and MAIL-34. The wait holds no Docket worker, and a test proves that twenty such
waits don't delay a send to a configured agent. How it waits is the sub-issue's to find: parking it
as an input is ruled out.

**The `inbox` prompt and the instructions' sentence.** Needs "A name is its inbox". MCP-42,
MCP-20's sentence, MCP-21's answering by `task_id`.

### Wave 5

**Two inboxes of one name: the subject and the client.** Needs sign-in and "Programs, labels and
who am I". AUTH-3, AUTH-4, AUTH-5, MAIL-24, MAIL-25, MAIL-26 (the listener's ownership), MCP-37's
subject and client, `Hotline-Client`.

### Wave 6

**End to end: a shared name, a cold start, an answer after ten minutes.** Needs every Hotline
sub-issue above. Design R18 and all: one name shared by two people and by two clients, a cold start
through a notifier, and an answer that takes ten minutes reaching the chat that asked. It also
holds R14: nothing of the design's two tables of what goes is left in the code, the config schema,
the spec or the wiki.

**Listening on request** (optional). Needs "Two inboxes of one name". MCP-43. Whether WebSockets
pass the gateway is the sub-issue's to try.

**The `ListAgents` block reads `_me`** (talent-show). Needs this epic released. Design R15: the
block shows the caller's name, its full address when it is shared, and how many messages wait.

## Other epics' issues

- #112 (Epic 10): #21 is to be rewritten as the early return to an inbox that is not live
  (A2A-18's note) and a card for each inbox. #22 is untouched. Neither is in this epic.
- #10, #24, #25 and #26 are untouched.

## Questions for Dr K

Each is an "Unsettled:" note in the spec, with a recommendation.

| Question | Recommendation | Needed by |
|---|---|---|
| Where `answer_timeout` and the inbox's week live (CFG-20) | a new `mail` section | A name is its inbox |
| One notification series per inbox or per message (MAIL-36) | per inbox | Notifiers |
| A repeat while the name is live (MAIL-36) | pause, and resume with the same id | Notifiers |
| What the `redis` notifier connects to (MAIL-40) | its own required `url` | Notifiers |
| What keeps a name live for 90 seconds (MAIL-30) | only requests on its inbox | A name is its inbox |
| The user part of a full address with no `preferred_username`, and the admin's (MAIL-24) | the subject; `admin` | Two inboxes of one name |
| An A2A caller's client (AUTH-4) | always `a2a`: A2A reads no other header | Two inboxes of one name |

## Left to the sub-issues

The design leaves these to the builder, and so does this plan: how the MCP task waits without a
worker, the exact pauses between repeats and where the repeat timer lives, whether the verifier
moves into `kubed-mcp` (ask Dr K first), what signs a listen address on a server with no token, and
whether WebSockets pass the gateway.

## Log

- 2026-12-25: the spec rows and this plan, from the approved design.
