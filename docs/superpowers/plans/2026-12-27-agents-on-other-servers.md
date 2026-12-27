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

- The design is proposed, and three questions wait for Dr K (below).
- Five sub-issues are filed: #168, #24, #158, #159 and #174. Two more are proposed: the outbound
  guard and agents that come and go.
- The epic's rows are written: CFG-21 to CFG-23, BCK-36, BCK-37 and MAIL-42 *(proposed)*, and CFG-2
  *(to go)*. Notes marked Unsettled under BCK-26 and BCK-30 say what #24's facts have to be checked
  against.
- Hotline pins `kubed-mcp` `>=0.17.0,<0.18`. References are in 0.18.0, and PyPI's newest is 0.18.2,
  which #168 pins: `>=0.18.2,<0.19`.
- #168's body says a missing reference stops the server. Dr K's comment overrides it (decision 1),
  and #168's spec follows CFG-23.

## Decisions

1. **References replace `{env:}`, and each credential fails alone** (CFG-21 to CFG-23). A token and
   an `events_secret` follow references with `references="optional"`, and are read on use, so a
   rotated file needs no restart. A missing reference stops only what needs it, as
   kubed-io/mcp-kb#203's D16 has it, except the server's own token, which is `kubed-mcp`'s and fails
   closed. `{env: NAME}` is refused with words that say what to write instead. A `params` value is a
   union item: plain text unless its scheme is answered, and read once at load, because it fills an
   address. A token written blank, or left out, still fails the load. A check that reads a
   credential, such as `events_secret`'s base64, runs on a reference's text where it is used, since
   `kubed-mcp` stops the load when a validator reads a reference that may be missing. Hotline trims
   nothing itself any more: an env var's text is taken as written. Each
   refusal is specified, and tested, where `kubed-mcp` makes it: an unknown scheme at the start
   (CON-6), and `env://` and `file://` at the load.
2. **#174 is not worth building.** Hotline has no lookup from a URL to a credential that a
   connection could replace. A backend's token rides on its own resolved config, in
   `base.auth_headers` (9 lines), `openai_responses.auth_headers` (3) and `_token` (6). None of the 18
   lines goes, and registering a connection per backend adds code. A backend whose host is a
   placeholder gets no connection at all. The guarantee #174 offered, that a token never reaches a
   host its backend didn't name, is BCK-36's, and holds without connections. Recommendation: close
   #174.
3. **A credential belongs to an origin the operator wrote** (BCK-36). Any request to that origin
   carries it: a card's interface on `card_url`'s origin, an entry on its catalog's own origin. It
   is never sent to a card's interface, a catalog's entry or a redirect on another origin, even one
   that resolves to the same place. No outbound request follows a redirect. That is the hole
   kubed-io/mcp-kb#206 found. An `a2a` entry's `headers` count as credentials, so #24 makes their
   values take references as `params` values do.
4. **A stranger's address is checked on the IP Hotline connects to** (BCK-37). Any address on an
   origin no config entry names must be `https`, carry no userinfo, and resolve only to public
   unicast addresses. The check runs inside the connect, on the address that is dialled, so
   rebinding the name between the check and the connect gains nothing. A catalog may let its entries
   into networks the operator lists for it. Its own origin, being the operator's, needs no such
   listing. A card's interface on another origin falls under the same check: it gets no
   credential, and must be public. (My call. If a remote needs its interface on another private
   host, #24 may give an `a2a` entry networks of its own, as a catalog has.)
   A2A push to a caller's URL (#22) is outside this epic, and falls under BCK-37 when it is built.
5. **A catalog's agents live in a namespace of their own** (MAIL-42). By default the namespace is
   the catalog's name. No configured agent, no other catalog and no notifier's exact item may be in
   it, and no name in it has an inbox. A catalog is never `default`, where most inboxes are. So an
   entry can't take a configured agent's name or an inbox's, in whichever order they arrive. A
   connection that names itself there sends as one naming a configured agent does.
6. **The set of a catalog's agents is kept in the store, and one replica refreshes it** (my call).
   "Agents that come and go" builds the set in the store, the registry and directory reading it
   beside the configured agents, and keeps inboxes out of the namespaces the sets claim. #159 builds
   the `catalogs` config with MAIL-42's load checks, the read and its timer, which write the set. A Docket timer per catalog reads it, and every replica reads the set from
   the store. A turn on any replica then finds the agent its task names, and the last good set
   survives a restart and a catalog that is down. A catalog agent that leaves fails its open tasks'
   next turn. It does not cancel a turn already sent.
7. **Text from a catalog is a stranger's words** (my call; #159 specifies it). Its names become
   slugs, and its descriptions and skills are cut short and stripped of control characters before a
   model sees them, in the index and in the agent tools.
8. **Hotline's own catalog** (#158) lists the enabled configured agents of the request's tenant, in
   that tenant, behind sign-in as the cards are (AUTH-2), each entry's `url` being its card with the
   tenant it is in. Whether a catalog's agents appear in it too is question 1.
9. **#24 checks its facts before its spec, and fixes BCK-26's "one-to-one"** against DOM-4.
   kagent's documentation has moved since #24 was written.
   A HITL response must list the extension in `extensions`. `ask_user` can now be answered, as
   Hotline has open questions (DOM-7). A URL elicitation is `AUTH_REQUIRED`. kagent serves cards
   only per agent and requires `A2A-Version: 1.0`. BCK-26's own polling predates background turns
   (BCK-32). The notes marked Unsettled under BCK-26 and BCK-30 list these.

## The sub-issues, in waves

A wave starts once the one before it has merged into `issue-169`.

| Wave | Sub-issue | Rows it makes true | What it must leave working | Overtakes |
|---|---|---|---|---|
| 1 | #168 Tokens and secret parameters take references, and the `{env:}` type goes | CFG-21, CFG-22, CFG-23; CFG-2 goes; CFG-15's `events_secret` check, for a value written in the config; the `{env:}` texts of CFG-8, CFG-15, CFG-16, CFG-17, CFG-19 and BCK-15, and of AGENTS.md | Every config that writes a literal token; the example config, regenerated `generated/`, the wiki pages that write `{env:}`; the pin at `kubed-mcp` `>=0.18.2,<0.19` | — |
| 1 | The outbound guard: a stranger's address is checked on the IP Hotline connects to *(proposed)* | BCK-36, BCK-37 | `openai_responses` and the `webhook` notifier unchanged for an operator's own addresses; the guarded client, for #24 and #159 | — |
| 2 | #24 The outbound `a2a` backend over JSON-RPC | BCK-22's `card_url`, BCK-24, BCK-25, BCK-26, BCK-30, CFG-15's `a2a` table | Its credentials under BCK-36, its interface on another origin under BCK-37; an end-to-end test against Hotline's own A2A front door | — |
| 2 | #158 Serve an AI Catalog of the agents at `/.well-known/ai-catalog.json` | Its own rows in A2A and HTTP; A2A-6's last sentence | The cards and `GET /agents` as they are; `tests/test_signin.py`'s `DOORS` | — |
| 2 | Agents that come and go: a live set of agents beside the configured ones *(proposed)* | Its own rows in BCK, STA and MAIL: a namespace a live set claims reaches no inbox and takes no touch, as MAIL-42 has it | Configured agents as they are; `Inboxes`, `TaskRecords._unmailed`, `Directory` and the notifier check reading the live set | — |
| 3 | #159 Read other servers' AI Catalogs: their A2A agents appear in Hotline | MAIL-42; its own rows in CFG, BCK and MCP | A catalog that is down changes nothing else and never stops the start; one Hotline reads another's | — |

#174 is filed and is not in a wave: decision 2 recommends closing it. The epic's pull request is
marked ready once every sub-issue filed here has ended, so #174 has to be closed first.

## Questions for Dr K

- **Before #158 and #159:** do agents read from another catalog appear in Hotline's own? The
  recommendation is no. Hotline isn't their publisher, the AI Catalog's projection rules would
  apply to their identifiers, and two Hotlines that read each other then cannot go round in
  circles.
- **Before #168:** a secret `params` value whose reference finds nothing at start. Either that agent
  alone is `offline` until a restart (recommended, as decision 1), or the load fails. The first takes
  that agent's resolution (BCK-27) out of the load's checks, a small change to the root validator.
- **#174:** close it (recommended, decision 2), or keep it.

## Log

- 2026-12-27: the epic's rows and this plan are written. Three questions are put to Dr K. Two
  sub-issues are proposed.
