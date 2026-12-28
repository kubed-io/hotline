# Agents on other servers (epic plan)

> **History.** Written on 2026-12-27 for [epic #169](https://github.com/kubed-io/hotline/issues/169),
> on its branch `issue-169`, once #142 was in `main`. It starts from the epic's text, Dr K's comment
> of 2026-12-27, the four issues the epic names, quick-mcp's
> `2026-12-26-config-references-design` and connections spec (CON-1 to CON-10), and the AI Catalog
> 0.9 release candidate (`ai-catalog.io/spec`). The epic's rows are in the wiki's
> `superpowers/specs/`, marked *(proposed)*, with *(to go)* on the ones it removes. Each sub-issue
> refines and builds its own rows. The spec carries no history: this plan holds the order and the
> decisions. Each sub-issue writes its own steps.

## Where we are

- Wave 1 is merged: #168 (#184) and #183, the outbound guard (#185). #158, the AI Catalog, merged
  ahead of its wave (#186). Dr K closed #174, and merged `main` into `issue-169` on 2026-12-28.
- Wave 2: #24, the `a2a` backend, is merged (#190). #189, "Agents that come and go", is building.
- Wave 3: "kagent's approvals over the `a2a` backend (BCK-30)" is written, and #159 follows #189.
  Each must end before the epic's pull request is marked ready.
- Built rows: CFG-21 to CFG-23 (CFG-2 is gone), BCK-36 and BCK-37 (each with a Mismatch note #159
  takes off), BCK-22's `card_url`, BCK-24 to BCK-26, BCK-38 and CFG-15's `a2a` table, A2A-24 and
  A2A-25, and CFG-7's `public_url` check. Still *(proposed)*: BCK-28 (#26's), BCK-30 and BCK-24's
  clause on an unparsable interface URL, DOM-3's `a2a` approvals, MAIL-42, and #189's STA-20 and
  BCK-39 on its branch.
- No question waits for Dr K.

## Decisions

1. **References replace `{env:}`, and each credential fails alone** (CFG-21 to CFG-23). A token and
   an `events_secret` follow references with `references="optional"`, and are read on use, so a
   rotated file needs no restart. A missing reference stops only what needs it, as
   kubed-io/mcp-kb#203's D16 has it, except the server's own token, which is `kubed-mcp`'s and fails
   closed. `{env: NAME}` is refused with words that say what to write instead. A `params` value is a
   union item: plain text unless its scheme is answered. It is checked at load with no read, and
   read once when the registry is built as the server starts, because it fills an address. A token written blank, or left out, still fails the load. A check that reads a
   credential, such as `events_secret`'s base64, runs on a reference's text where it is used, since
   `kubed-mcp` stops the load when a validator reads a reference that may be missing. Hotline trims
   nothing itself any more: an env var's text is taken as written. Each
   refusal is specified, and tested, where `kubed-mcp` makes it: an unknown scheme at the start
   (CON-6), and `env://` and `file://` at the load. A secret `params` value whose reference finds
   nothing puts that agent alone `offline` until a restart (Dr K, 2026-12-27). So does one that
   reads but makes its URL fail CFG-3. Every other agent loads as before. The value is read when
   the registry is built, as the server starts, since `kubed-mcp` stops the load when a validator
   reads a reference that may be missing. An answer to such an agent's task is refused as offline,
   and only a queued turn, a pending check or its `job:` timer fails with the no-credential text
   (#168's plan). #168 also rewrites what ties `offline` to `enabled`: DOM's `status`, CFG-8's `enabled`,
   MCP-9's offline text and BCK-27's "fails the load".
2. **#174 is not worth building, and Dr K closed it.** Hotline has no lookup from a URL to a credential that a
   connection could replace. A backend's token rides on its own resolved config, in
   `base.auth_headers` (9 lines), `openai_responses.auth_headers` (3) and `_token` (6). None of the 18
   lines goes, and registering a connection per backend adds code. A backend whose host is a
   placeholder gets no connection at all. The guarantee #174 offered, that a token never reaches a
   host its backend didn't name, is BCK-36's, and holds without connections.
3. **A credential belongs to an origin the operator wrote** (BCK-36). Any request to that origin
   carries it: a card's interface on `card_url`'s origin, an entry on its catalog's own origin. It
   is never sent to a card's interface, a catalog's entry or a redirect on another origin, even one
   that resolves to the same place. No outbound request follows a redirect. That is the hole
   kubed-io/mcp-kb#206 found. An `a2a` entry's `headers` count as credentials, so #24 makes their
   values take references (BCK-24). A `headers` value is read on use, as a token is, and one whose
   reference finds nothing stops that backend's requests as a missing token does (CFG-23's first
   bullet). This settles BCK-24's Unsettled note when #24 builds it.
4. **A stranger's address is checked on the IP Hotline connects to** (BCK-37). Any address on an
   origin no config entry names must be `https`, carry no userinfo, and resolve only to public
   unicast addresses. Site-local is refused, and an IPv6 address that carries an IPv4 address (mapped,
   compatible, NAT64, 6to4, Teredo) is judged by that IPv4 address too. Python's `ipaddress` calls
   `64:ff9b::a9fe:a9fe`, `::10.0.0.1` and `fec0::1` global, so its `is_global` alone is not the
   check (Dr K, 2026-12-27). The guard's tests take one address of each form: those three, and one
   each in `2002::/16`, `2001::/32`, `64:ff9b:1::/48` and `::ffff:0:0/96`. TLS still checks the
   certificate against the host's name while the guard dials the IP. The check runs inside the
   connect, on the address that is dialled, so
   rebinding the name between the check and the connect gains nothing. A catalog may let its entries
   into networks the operator lists for it. Its own origin, being the operator's, needs no such
   listing. A card's interface on another origin falls under the same check: it gets no
   credential, and must be public. (My call. If a remote needs its interface on another private
   host, #24 may give an `a2a` entry networks of its own, as a catalog has.)
   A2A push to a caller's URL (#22) is outside this epic, and falls under BCK-37 when it is built.
   The guard refuses outright what Python's `ipaddress` already calls not global, the 6to4,
   Teredo, IPv4-mapped and `64:ff9b:1::/48` forms among them, which BCK-37 allows. It judges a
   global IPv6 address by the IPv4 address it carries, in the IPv4-compatible and
   `64:ff9b::/96` forms (my call, writing the guard's issue).
   A set of allowed networks belongs to a client and its pool, never to one request: a pooled
   connection that one caller's allowance opened would otherwise serve another caller's request to
   the same origin. `StrangerClient` hands out one client per network set, cached, and closes them
   with the server. `StrangerRefused` is a plain exception with a fixed reason, not a
   `HotlineError`: no front door renders it, as #24 turns it into a failed turn and #159 into a log
   line. The stranger client fails a 3xx itself (#183's rulings, 2026-12-27).
5. **A catalog's agents live in a namespace of their own** (MAIL-42). By default the namespace is
   the catalog's name. No configured agent, no other catalog and no notifier's exact item may be in
   it, and no name in it has an inbox. A catalog is never `default`, where most inboxes are. So an
   entry can't take a configured agent's name or an inbox's, in whichever order they arrive. A
   connection that names itself there sends as one naming a configured agent does.
6. **The set of a catalog's agents is kept in the store, and one replica refreshes it** (my call).
   "Agents that come and go" builds the set in the store, the registry and directory reading it
   beside the configured agents, and keeps inboxes out of the namespaces the sets claim. #159 builds
   the `catalogs` config with MAIL-42's load checks, the read and its timer, which write the set.
   A Docket timer per catalog reads it, and every replica reads the set from the store. A turn on
   any replica then finds the agent its task names, and the last good set survives a restart and a
   catalog that is down. #189 settled these:
   - The record is `l:<source>:agents` (`records.live_agents_key`), written with
     `Store.update(notify=True)`, so its `changed:` topic wakes the other replicas. An unchanged set
     writes nothing.
   - `BackendRegistry.replace_live` keeps the sets in memory, so every lookup stays synchronous. A
     `LiveAgents` loader (`hub/live.py`) fills them before the server serves, on each `changed:`
     message, and every 30 s. A first load that fails starts that source empty.
   - `Directory.cards(live=False)` is what `A2A.catalog` and `default_agent` read. Notifier globs
     pass over a claimed namespace. `/health` lists configured agents only. The A2A door serves a
     live agent as any other.
   - A live agent's tool is listed only when the session's `Hotline-Agents` selects it, since one
     source may hold 500. With no selection it is still in the index and in `GET /agents`, and a
     send to its address reaches it (MCP-23, as #189 writes it).
   - An open task of a live agent that left fails with `the agent is no longer listed`
     (`NOT_LISTED`), on its next turn and on a pending task's `check:` or `job:` alike. A turn
     already sent is not cut. A configured agent's keeps `AGENT_GONE`.

   A catalog and its cards are read with limits on their size, on the number of entries and on the
   time a read takes, so that a hostile or broken one can't fill the store (Dr K, 2026-12-27; #159
   sets the numbers).
7. **Text from a catalog is a stranger's words** (my call; #159 specifies it). Its names become
   slugs, and its descriptions and skills are cut short and stripped of control characters before a
   model sees them, in the index and in the agent tools.
8. **Hotline's own catalog** (#158) lists the enabled configured agents of the request's tenant, in
   that tenant, behind sign-in as the cards are (AUTH-2), each entry's `url` being its card with the
   tenant it is in. A catalog's agents never appear in it (Dr K, 2026-12-27). Hotline isn't their
   publisher, and two Hotlines that read each other can't go round in circles.
   An entry's identifier is `urn:air:<host>:<namespace>/<name>:a2a`. The host is that of the base
   URL (A2A-2), lowercased, with no port. Outside `default` the name part starts with the tenant,
   `<tenant>/<namespace>/<name>`, because each tenant's card is another endpoint and a client that
   merges catalogs must not take two for one (#158, 2026-12-27). The catalog is a Level 1 catalog,
   with `specVersion` `"0.9"`, no `host` object and no `representativeQueries`.
   It lists every card A2A-5 serves, so an agent that is not `offline`. An IPv6 host writes each
   `:` as `-`. #158 also refuses, at load, an `a2a.public_url` that isn't an absolute `http(s)` URL
   with a host (CFG-7). Without that check such a value makes every card's URLs wrong and the
   catalog a 500. `A2A.catalog` (`a2a/service.py`) is the one chooser of the catalog's agents, and
   `mapping.identifier_of` the one builder of an identifier. #189 keeps live agents out of it with
   `Directory.cards(live=False)`, and a test holds it.
9. **#24 checks its facts before its spec, and fixes BCK-26's "one-to-one"** against DOM-4.
   kagent's documentation has moved since #24 was written.
   A HITL response must list the extension in `extensions`. `ask_user` can now be answered, as
   Hotline has open questions (DOM-7). A URL elicitation is `AUTH_REQUIRED`. kagent serves cards
   only per agent and requires `A2A-Version: 1.0`. BCK-26's own polling predates background turns
   (BCK-32). The notes marked Unsettled under BCK-26 and BCK-30 listed these; BCK-30's is settled
   by its rewrite (log, 2026-12-28).
   #24 settled them:
   - A remote turn still running is pending, and its check is one `GetTask`.
   - `REJECTED` and `AUTH_REQUIRED` fail the turn.
   - A kagent pause made without the extension is one open question.
   - Kagent's approvals (BCK-30) are their own sub-issue.
   - The hub tells every backend's `cancel` after a failed turn or check, without its old
     `response_id` gate. `openai_responses.cancel` sends nothing without a background response, and
     the `a2a` backend cancels only a remote task that isn't over. So no backend has a second cancel
     path (BCK-16, BCK-33).
   - Its end-to-end test runs against a mock A2A server. A test of one Hotline against another
     belongs on Redis.
10. **A stranger learns nothing of who writes** (BCK-38, Dr K, 2026-12-27). An `a2a` request
    carries the message and what A2A needs, and no user name, subject, identity, inbox address or
    Hotline id, unless the entry turns the sender on. A catalog's agents have it on only when their
    catalog does. #24 builds the row and the entry's switch (my call: off by default on every `a2a`
    entry too), and #159 the catalog's switch.

## The sub-issues, in waves

A wave starts once the one before it has merged into `issue-169`.

| Wave | Sub-issue | Rows it makes true | What it must leave working | Overtakes |
|---|---|---|---|---|
| 1 | #168 Tokens and secret parameters take references, and the `{env:}` type goes | CFG-21, CFG-22, CFG-23; CFG-2 goes; CFG-15's `events_secret` check, for a value written in the config; the `{env:}` texts of CFG-8, CFG-15, CFG-16, CFG-17, CFG-19 and BCK-15, and of AGENTS.md | Every config that writes a literal token; the example config, regenerated `generated/`, the wiki pages that write `{env:}`; the pin at `kubed-mcp` `>=0.18.2,<0.19` | — |
| 1 | The outbound guard: a stranger's address is checked on the IP Hotline connects to | BCK-36, BCK-37 | `openai_responses` and the `webhook` notifier unchanged for an operator's own addresses; `kubed/hotline/backends/outbound.py` with `origin_of`, `carries_credentials`, `refusal_of` and `StrangerClient`, the one way #24 and #159 reach an address Hotline didn't take from its config | — |
| 2 | #24 The outbound `a2a` backend over JSON-RPC | BCK-22's `card_url`, BCK-24, BCK-25, BCK-26, BCK-38, CFG-15's `a2a` table; BCK-16 and BCK-33 without the `response_id` gate | Its credentials under BCK-36, its interface on another origin under BCK-37; an end-to-end test against a mock A2A server | — |
| 2 | #158 Serve an AI Catalog of the agents at `/.well-known/ai-catalog.json` | Its own rows in A2A and HTTP; A2A-6's last sentence | The cards and `GET /agents` as they are; `tests/test_signin.py`'s `DOORS` | — |
| 2 | #189 Agents that come and go: a live set of agents beside the configured ones | STA-20, BCK-39, MAIL-42's inbox half, BCK-36's amendment, and the live-agent clauses of TNT-4, MCP-7, MCP-23, A2A-6, HTTP-1, DOM-1, MAIL-34, MAIL-41, BCK-27, BCK-33 and BCK-34 | Configured agents as they are; `Inboxes`, `TaskRecords._unmailed`, `Directory` and the notifier check reading the live set | — |
| 3 | kagent's approvals over the `a2a` backend (BCK-30), after #24 | BCK-30 | The plain backend's open question for a pause made without the extension | — |
| 3 | #159 Read other servers' AI Catalogs: their A2A agents appear in Hotline | MAIL-42; its own rows in CFG, BCK and MCP, the catalog's switch of BCK-38 and its read limits | A catalog that is down changes nothing else and never stops the start; one Hotline reads another's | — |

The epic's pull request is marked ready once every sub-issue filed here has ended, #159 included.

## Questions for Dr K

None open.

## Log

- 2026-12-27: the epic's rows and this plan are written. Three questions are put to Dr K. Two
  sub-issues are proposed.
- 2026-12-27: Dr K took the three recommendations: a catalog's agents stay out of Hotline's own
  catalog, a missing secret `params` value takes its agent alone offline, and #174 is closed. He
  ticked the outbound guard, and added BCK-37's IPv4-in-IPv6 forms and site-local, BCK-38, and
  #159's read limits.
- 2026-12-27: the outbound guard's issue is written. Its interface is in its row of the waves
  table: #24 and #159 build on it.
- 2026-12-27: #168's spec is approved. The guard (#183) takes its allowed networks per client, and
  `StrangerRefused` is a plain exception.
- 2026-12-27: #183's plan and #168's plan are approved. A `params` value is read as the server
  starts, and a missing `headers` reference acts as a missing token does (#24).
- 2026-12-27: #183's pull request (#185) is approved. BCK-36 and BCK-37 are built, each with a
  Mismatch note that #24 and #159 take off as they build their parts. They resolve `StrangerClient`
  from the container, send credentials only where `carries_credentials` says, and catch
  `StrangerRefused` beside `httpx2.HTTPError`.
- 2026-12-27: #158's identifier names its tenant outside `default`.
- 2026-12-27: #158's plan is approved. The `a2a.public_url` load check is folded into it, not filed
  apart.
- 2026-12-27: #158's pull request (#186) is approved: A2A-24, A2A-25 and CFG-7's `public_url`
  check are built.
- 2026-12-28: #168's pull request (#184) is approved, so wave 1 is done. Wave 2 starts: #24 gets its
  brief, and "Agents that come and go" is offered to Dr K. #24's calls, settled in its brief:
  - a remote turn still running is a pending turn whose `check:` calls `GetTask` (BCK-32, BCK-33);
  - a remote `REJECTED` or `AUTH_REQUIRED` fails the turn with a fixed text;
  - kagent's `ask_user_request` becomes question inputs (since split out with BCK-30, below);
  - BCK-28 stays *(proposed)* for #26;
  - a request to the operator's own origin goes through the shared client, and one to any other
    origin goes through `StrangerClient`.
- 2026-12-28: #24's spec and plan are approved. BCK-30 is split out, and the hub's cancel is
  backend-neutral. #189's spec is approved. Its departed agent gets `NOT_LISTED`, and a live agent's
  tool is listed only when selected. Dr K merged `main` into `issue-169`.
- 2026-12-28: #24's pull request (#190) is approved. The `a2a` backend is built (BCK-24 to BCK-26,
  BCK-38, CFG-15's `a2a` table), and the hub tells every backend's `cancel` after a failed turn or
  check. An `a2a` cancel that finds no card in its process reads it first, within its 2 s bound, so
  a cancel on another replica or after a restart still reaches the remote (BCK-26, kept). Left for
  "kagent's approvals": a card interface URL that doesn't parse escapes `_rpc` as `InvalidURL`, and
  should make the card offer no interface (BCK-24).
- 2026-12-28: "kagent's approvals over the `a2a` backend (BCK-30)" is written. BCK-30 is rewritten
  as it decides, settling its Unsettled note:
  - tool approvals become approval inputs;
  - `ask_user` questions become question inputs, a choice taking its options and a multiple one
    open;
  - every answer is held, then sent as one response;
  - the extension is listed in the message's `extensions`;
  - an unknown payload is BCK-26's open question;
  - the `a2a` kind's `approvals` is `true` (DOM-3).

  BCK-24 gains the clause that an unparsable interface URL is no interface.
- 2026-12-28: #189's pull request (#191) is approved. STA-20, BCK-39, MAIL-42's inbox half and
  BCK-36's amendment are built. `LiveSources()` is empty until #159 declares its catalogs. Calls for
  #159:
  - A live agent's `backend` entry is set by #159 from the catalog's config, never read from a
    stranger's record, so a catalog entry can't choose a URL or a credential.
  - Nothing reads `BackendConfig.origins` yet. #159 makes the `a2a` backend take a live agent's
    origins from it, in place of `card_url`'s, and reach every other origin through
    `StrangerClient` with the catalog's networks.
  - A stranger's `params` values still keep control characters, and an `env://`-looking value
    passes CFG-3 as the host `env`. #159 cleans them, and requires a card URL to be an absolute
    `https` URL.
  - `LiveAgent` forbids extra keys, so a rolling upgrade that adds a field fails older replicas'
    loads. #159 makes it ignore keys it doesn't know.
  - `Directory.unknown` lists every live agent in its refusal. #159 caps the list.
- 2026-12-28: #202's spec and plan are approved, in four tasks:
  - `nested` approvals are answered from the block's own `tools`, and the caller's reason goes
    only with a rejection;
  - a subagent's name loses control and format characters;
  - a request with a `url_elicitation` tool falls back to the generic question;
  - Hotline adds no chain ids;
  - a card whose `capabilities` don't parse declares no extension.
- 2026-12-28: the epic's wiki held unresolved conflict markers in MCP-9 from the merge of `main`.
  They are resolved here as #159 resolved them, keeping `main`'s refusal text and "online: enabled,
  and resolved (CFG-23)". #159's spec and plan are approved, in seven tasks. Rows:
  - CFG-24 for the `catalogs` config, and BCK-40 for reading a catalog;
  - the whole-placeholder `card_url: "{card}"`, which a catalog's `backend` must have;
  - card reads stop past 1 MiB, a configured agent's included;
  - a read timer `l:<catalog>:read`, re-armed by every replica each 60 s;
  - names from the identifier's last segment, a clash within one catalog skipped and counted.
- 2026-12-28: #202's pull request (#204) is approved. BCK-30, BCK-24's clause and DOM-3's `a2a`
  approvals are built. A tool's shown `args` escape `Cc` and `Cf` characters (Dr K's
  `escape-args`), and `metadata` keeps them as given. Left as a touch-up for the end: U+2028 and
  U+2029 still pass raw into names and shown `args`. #159 strips them from a catalog's text, and the
  epic's pull request escapes them in `a2a_hitl.py` as it escapes `Cc` and `Cf`.
