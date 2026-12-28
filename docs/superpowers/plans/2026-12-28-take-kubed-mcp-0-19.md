# Take kubed-mcp 0.19: folders back in web chats, and Hotline's stand-ins go: Implementation Plan (#198)

> **History.** Planned on 2026-12-28 on the branch `issue-198`, against `main` at 1ff625d
> (v0.11.0), from #198's design, which Dr K approved through the orchestrator. His answers:
> `old-addresses` is `say-plainly` (nothing moves; the changelog and the Clients page say how to
> reach the old address), `folder-address-in-texts` is `keep-index`, and `inbox-names-check-mail`
> is `name-prompt`, worded for the person and never read by Gemini on the web's model. This plan
> finishes no draft: it adds *(proposed)* parts to AUTH-4 (`auth.md`), CFG-2 (`config.md`) and
> MCP-46 (`mcp-surface.md`), each with its Mismatch where the code differs, and rewords MCP-20's and
> MCP-42's reason for naming an index. The spec carries no history; this plan holds the order and
> the decisions. Line numbers were checked against the branch at planning time.
> When `main` was merged into epic #169, decision 2 gave way to #168: a backend's token, its events
> secret and `params` take `env://` and `file://` references there, `{env: NAME}` is refused, and
> CFG-2 is gone from the spec (CFG-21 to CFG-23 in its place).

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Hotline runs on kubed-mcp 0.19, takes its client names (`claude-ai`, `gemini-web`) and its
way to word the resource tools, and lists the folders "Agents" and "Inbox" to every client, so a
person on claude.ai can attach them.

**Architecture:** Task 1 moves the pin and deletes what 0.19 makes needless at boot (`CLIENTS`),
keeping every behaviour but the client names. Task 2 hands the resource tools' words to
`mcp.describe_resource_tools`, drops the folder filter, and adds the Inbox row's sentence for the
person in the same `on_list_resources` hook. `components.py` only loses `CLIENTS` and gains one
call, so epic 12's branch (#169) merges easily.

**Tech Stack:** Python 3.11+, kubed-mcp 0.19 (`describe_resource_tools`, `delivery.Resolved`,
`ReadTheIndex`), FastMCP's in-process `Client`, pytest.

**Spec:** the wiki's `superpowers/specs/`: AUTH-4 (`auth.md`) and CFG-2 (`config.md`) in task 1;
MCP-46, MCP-20 and MCP-42 (`mcp-surface.md`) in task 2.

The plan is small enough to build without subagents.

## Global Constraints

- Python 3.11 floor: no 3.12+ syntax.
- FastMCP and MCP symbols come through `kubed.mcp` (AGENTS.md rule 2); tests may import
  `fastmcp.Client` for the in-process client.
- `components.py` changes only where this plan says: epic 12 (#169) edits it on its own branch.
- MCP-46's words for the two resource tools (`instructions.LIST_RESOURCES`, `READ_RESOURCE`,
  `READ_MAIL`) do not change.
- No text a model reads on `gemini-web` names a prompt (MCP-46, MCP-20's Mail line).
- `CHANGELOG.md`: only `[Unreleased]`. `[0.11.0]`'s lines about `claude`/`gemini` and the folders
  stand as released.
- A config or route change regenerates `generated/` and the wiki pages in the same task.

## Design

1. **The pin** (task 1). `pyproject.toml:46` becomes `kubed-mcp[tasks,store]>=0.19.0,<0.20` and
   `:62` `kubed-mcp[telemetry]>=0.19.0,<0.20`. What each kubed-mcp line from 0.18.0 to 0.19.0 means
   here:
   - 0.18.0, `env://NAME` / `file://PATH` config values: they reach Hotline's credential fields
     unasked (kubed-mcp follows references on every `SecretStr` position by default), and an
     `env://` read keeps a trailing newline that Hotline's `{env: NAME}` strips (BCK-2). So the
     three credential fields opt out (decision 2).
   - 0.18.0, `add_connection` / `Connections`: unused here.
   - 0.18.1, the `heartbeat` hang on 3.11: nothing to do; the 3.11 CI leg covers it.
   - 0.18.2, `Connections.read`'s real-path rule: unused here.
   - 0.19.0, the client names and `describe_resource_tools`: tasks 1 and 2. The instructions
     appended to `read_resource` for `gemini-web` (kubed-mcp's DLV-26) apply only where the server
     set no words, so Gemini gets Hotline's words alone once task 2 sets them.
   - 0.19.0, a folder's own address reads its `_index.md` (SKL-18): task 2 lists the folders.
   - 0.19.0, BREAKING `NameTheIndex` → `ReadTheIndex`, `FolderNotFound` gone: `grep` finds neither
     in Hotline.
   - kubed-mcp's own dependencies are unchanged from 0.17.0 to 0.19.0 (its `pyproject.toml` diff is
     lint config), so the `telemetry` extra and the image change by the pin alone. The
     `Dockerfile`'s check that `pyroscope` and `opentelemetry.sdk` import holds the image in CI.
2. **Credential fields follow no kubed-mcp reference** (task 1; my call, CFG-2). `events_secret`
   (`backends/base.py:142`), `auth.token` (`:226`) and `params` (`:319`) get
   `json_schema_extra={"references": False}` (kubed-mcp reads the key from pydantic's `Field`), so
   a value written `env://…` or `file://…` stays the text it is today. Taking kubed-mcp's
   references, with a file that follows rotation, is a later change once kubed-mcp trims an
   `env://` read; that is a request upstream, never a stand-in here.
3. **`CLIENTS` goes** (task 1): `components.py:184-191` and the `add_client` loop at `:244-245`.
   kubed-mcp 0.19 knows claude.ai (`claude-ai`), Gemini on the web (`gemini-web`) and Antigravity
   by its User-Agent. `visibility.TELLS` (`visibility.py:114`) becomes `{"claude-ai"}` in task 1 so
   claude.ai keeps kubed-mcp's words; task 2 moves it.
4. **Old addresses stay behind** (`say-plainly`, task 1). A chat that was `<name>@claude` or
   `<name>@gemini` reaches its old mail by adding `client=claude&resources=off` (or
   `client=gemini&resources=off`) to its connector's address: `client=` names the client, and
   `resources=off` keeps the resource tools, which `client=claude` alone turns off. The changelog
   and `wiki/Clients.md` say so; a test holds it.
5. **The resource tools' words through kubed-mcp** (task 2, MCP-46). In `mcp/instructions.py`:
   `TELLS = frozenset({"claude-ai"})` (moved from `visibility.py`) and
   `resource_tool_words_for(name: str) -> Callable[[Resolved], str | None]`, whose function returns
   None for a delivery whose `client.name` is in `TELLS`, None when `caller_of()` raises a
   `HotlineError` (a bad header is refused at its door, never logged here), and otherwise
   `resource_tool_words(caller_of().tools)[name]`. `McpComponent.register` calls
   `mcp.describe_resource_tools(list_resources=resource_tool_words_for("list_resources"),
   read_resource=resource_tool_words_for("read_resource"))` beside `mcp.instructions(...)`.
   `visibility._described` (`:117-130`) goes, and `on_list_tools` (`:291`) takes the tools as
   `call_next` gives them.
6. **Folders listed, and the Inbox row's sentence** (task 2, MCP-46). `on_list_resources`
   (`visibility.py:306-313`) no longer filters folders. It returns `call_next`'s rows, with the
   `a2a://inbox` row replaced by a copy (`row.model_copy(update={"description": …})`, never the
   registered row) whose description ends with `CHECK_MAIL`, unless
   `delivery.current().client.name` is in `NO_PROMPTS = frozenset({"gemini-web"})`, or there is no
   request (`context.fastmcp_context is None`, as the wiki generator lists). `CHECK_MAIL = "Run the
   prompt check-mail to read and answer all of it."` lives in `mcp/library.py` beside
   `INBOX_DESCRIPTION`, which keeps no prompt. `FOLDER` (`visibility.py:133`) goes if nothing else
   reads it. `list_resources` returns the rows `resources/list` gives through this middleware, so
   both carry the sentence alike.
7. **Texts keep the index** (`keep-index`, task 2). No text changes address; MCP-20, MCP-42 and the
   AGENTS.md invariant at line 142 lose "a folder's own address is a miss".

## Review Focus

1. A web chat that wants its old address: `?client=claude&resources=off` keeps `<name>@claude` and
   the resource tools (task 1, `test_an_old_client_name_keeps_its_address_and_the_resource_tools`).
2. A credential written `env://NAME` that an operator meant as kubed-mcp's reference: it is text, as
   in 0.11, never read from the environment with its newline (task 1).
3. claude.ai behind a gateway: `hl+a2a://agents` reads as its index, as the plain read does
   (task 2, prefix `hl`).
4. A bad `Hotline-Tools` header on a `read_resource` call: refused with the header's own text, and
   nothing logged at error by the words function (task 2).
5. Gemini on the web: neither `resources/list`'s Inbox row, the `list_resources` result nor
   `read_resource`'s description names `check-mail`, and `read_resource` carries Hotline's words
   without kubed-mcp's appended instructions (task 2).

---

### Task 1: Pin kubed-mcp 0.19, and its client names

**Files:**
- Modify: `pyproject.toml:46`, `:62`
- Modify: `kubed/hotline/components.py:184-191`, `:244-245`
- Modify: `kubed/hotline/mcp/visibility.py:114` (`TELLS` to `{"claude-ai"}`)
- Modify: `kubed/hotline/backends/base.py:142`, `:226`, `:319`
- Modify: `generated/*` and `wiki/Configuration.md` (regenerated)
- Modify: `wiki/superpowers/specs/auth.md` (AUTH-4), `wiki/superpowers/specs/config.md` (CFG-2)
- Modify: `wiki/Clients.md`, `CHANGELOG.md`
- Test: `tests/test_packaging.py:141`, `:162`; `tests/test_visibility.py:596-619`;
  `tests/test_config.py`

**Seams:**
- *The served MCP app over in-process HTTP* (`tests/test_visibility.py`'s `over_http`, with
  `client_info` and `User-Agent`): catches a client named otherwise than kubed-mcp 0.19 names it,
  and an old address that `client=…&resources=off` no longer reaches. It misses claude.ai's real
  handshake beyond its name and User-Agent.
- *The config load* (`tests/test_config.py`'s `load(environ=…)`, kubed-mcp's `load_config`): catches
  a credential field that follows a kubed-mcp reference. It misses nothing at the backend, whose
  use of the token is unchanged.
- *The packaging guard* (`tests/test_packaging.py`): the pin as written, already there.

**Interfaces:**
- Produces: `visibility.TELLS == frozenset({"claude-ai"})`, which task 2 moves to
  `instructions.TELLS`.

- [ ] **Step 1: Update the pin guards, and see them fail.** `tests/test_packaging.py:141` expects
  `"kubed-mcp[tasks,store]>=0.19.0,<0.20"` and `:162` `SpecifierSet(">=0.19.0,<0.20")`.
  Run: `pytest tests/test_packaging.py -q`. Expected: FAIL on both.
- [ ] **Step 2: Move the pin** (design 1), then `pip install -e ".[test,build]"` and
  `pip show kubed-mcp` shows `0.19.x`. Run `pytest tests/test_packaging.py -q`: PASS.
- [ ] **Step 3: Rewrite the web-client test.** In
  `test_a_web_client_is_known_by_what_it_says_of_itself`, the rows are
  `("Anthropic/ClaudeAI", "Claude-User", "claude-ai")`, `("Gemini", "Google", "gemini-web")` and
  `("antigravity-client", "antigravity-client/2.43.0", "antigravity")`; 0.11's `("mcp", "Google", …)` row goes, since
  kubed-mcp 0.19's CLT-7 guesses `google` only with no `clientInfo`; `who["address"] == f"web@{name}"`, and
  `("a2a://inbox/next" in told["read_resource"]) is (name != "claude-ai")`. Add
  `test_an_old_client_name_keeps_its_address_and_the_resource_tools`, parametrised over
  `("Anthropic/ClaudeAI", "Claude-User", "claude")` and `("Gemini", "Google", "gemini")`: with
  `url=f"http://test/mcp?client={old}&resources=off"` and the same headers and `client_info`, `_me`'s
  `address == f"web@{old}"` and `{"list_resources", "read_resource"} <= set(await listed(client))`.
  Run: `pytest tests/test_visibility.py -q -k "web_client or old_client"`. Expected: FAIL (the
  `CLIENTS` table still names them `claude` and `gemini`).
- [ ] **Step 4: Delete `CLIENTS` and its loop** (design 3) and set `TELLS = frozenset({"claude-ai"})`.
  Run the same tests: PASS.
- [ ] **Step 5: Pin the credential fields.** Add to `tests/test_config.py`
  `test_a_credential_field_takes_no_kubed_mcp_reference(monkeypatch)`: with `ASSISTANT_TOKEN=tok`
  and `SIG=sv` set, a config loaded through `load(environ=…)` with a backend's
  `auth: {"type": "bearer", "token": "env://ASSISTANT_TOKEN"}` and an agent's
  `params: {"sig": "env://SIG"}` (on `SAS_BACKEND`) gives
  `token.get_secret_value() == "env://ASSISTANT_TOKEN"` and `params["sig"] == "env://SIG"`; and
  `test_an_events_secret_takes_no_kubed_mcp_reference`: `events_secret: "file://secret"` fails the
  load at `events_secret`'s own check, and the error doesn't say the file is missing. Run them:
  FAIL. Add `json_schema_extra={"references": False}` to the three fields (design 2): PASS. The
  existing `{env: NAME}` tests stay green. If the `params` case still reads the variable (the
  opt-out not reaching a dict's values), stop and report it: CFG-2 changes only with Dr K.
- [ ] **Step 6: Regenerate.** `python -m kubed.mcp.generate kubed.hotline.main:create_app --write`
  and `python scripts/generate_wiki.py`; read the diff of `generated/` and `wiki/Configuration.md`
  and keep only what 0.19 and step 5 explain.
- [ ] **Step 7: Docs.** Take *(proposed)* and the Mismatch off AUTH-4 and *(proposed)* off CFG-2.
  In `wiki/Clients.md`, add a section `## claude.ai and Gemini on the web` before `## n8n`: kubed-mcp
  names them `claude-ai` and `gemini-web` and gives them `list_resources` and `read_resource`
  unasked; a chat that Hotline 0.11 knew as `<name>@claude` or `<name>@gemini` keeps its mail and
  conversations at that address, which it reaches by adding `client=claude&resources=off` (or
  `client=gemini&resources=off`) to the connector's address, while `client=` alone loses the resource
  tools. Until the old inbox lapses (`mail.inbox_ttl` after its last mail), the name has two inboxes,
  so each is shown by its full address and a plain `to` that both could answer is settled as
  MAIL-25 says; the section says so in a sentence. Under `CHANGELOG.md`'s `[Unreleased]`, `### Changed`: `- **BREAKING:** A web chat known as
  \`<name>@claude\` or \`<name>@gemini\` is now \`<name>@claude-ai\` or \`<name>@gemini-web\`. Its
  open mail and conversations stay at the old address: add \`client=claude&resources=off\` (or
  \`client=gemini&resources=off\`) to the connector's address to reach them, and until it lapses
  the name shows both full addresses.`
- [ ] **Step 8: Verify.** `ruff check .`, `ruff format --check .`, `pytest`,
  `python scripts/generate_wiki.py --check`,
  `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`, and model-docs' check on
  `wiki/superpowers/specs`: nothing new against the base (it fails today on four links in
  `Specification.md` to design files that aren't there). All pass.

### Task 2: The resource tools' words through kubed-mcp, and the folders listed to every client

**Files:**
- Modify: `kubed/hotline/mcp/instructions.py:58-78` (`TELLS`, `resource_tool_words_for`)
- Modify: `kubed/hotline/components.py` (one `describe_resource_tools` call in
  `McpComponent.register`)
- Modify: `kubed/hotline/mcp/visibility.py:56`, `:113-133`, `:291`, `:306-313`
- Modify: `kubed/hotline/mcp/library.py:110-117` (`CHECK_MAIL` beside `INBOX_DESCRIPTION`)
- Modify: `wiki/Tools.md`, `wiki/Resources.md` (regenerated, if they change)
- Modify: `wiki/superpowers/specs/mcp-surface.md` (MCP-46), `AGENTS.md:142`, `wiki/Clients.md`,
  `CHANGELOG.md`
- Test: `tests/test_visibility.py:565-636`

**Seams:**
- *The served MCP app over in-process HTTP* (`over_http`, as `claude-ai`, `gemini-web` and
  `?client=vscode`, plain and with `Hotline-Resource-Prefix`): `tools/list`'s descriptions,
  `resources/list`'s rows, the `list_resources` and `read_resource` tools, and a plain
  `resources/read` of a folder's own address, which is what claude.ai sends when a person attaches
  a folder. It catches a folder left out, a folder that misses, the sentence where Gemini reads it,
  and Gemini given both word sets. It misses claude.ai's own attach menu, which Dr K checks by hand
  after the release.

**Interfaces:**
- Consumes: `visibility.TELLS` from task 1, moved here to `instructions.TELLS`.
- Produces: `instructions.resource_tool_words_for(name: str) -> Callable[[Resolved], str | None]`,
  `library.CHECK_MAIL: str`, `visibility.NO_PROMPTS: frozenset[str]`.

- [ ] **Step 1: Write the folder tests.** Replace
  `test_a_client_with_resources_off_is_listed_no_folder` with
  `test_every_client_is_listed_both_folders`: as the plain client, as `VSCODE`, and as claude.ai
  (`client_info` `Anthropic/ClaudeAI`, `User-Agent: Claude-User`, `Hotline-Agent: web`), the set of
  `resources/list` URIs is the same and holds `a2a://agents` and `a2a://inbox`; on the two with
  resources off, `list_resources`' rows equal that set and every listed row reads with text. Add
  `test_claude_ai_reads_a_folder_as_its_index`, parametrised over prefix `""` and `"hl"` (with
  `{"Hotline-Resource-Prefix": "hl+"}` as `test_the_resource_tools_say_what_the_instructions_would`
  sets it): as claude.ai, `read_resource(f"{at}a2a://agents")[0].text ==
  read_resource(f"{at}a2a://agents/_index.md")[0].text`, and the same for `a2a://inbox`; with
  `Hotline-Agents: assistant` and with `Hotline-Tenant: other` added, the folder's text still equals
  its index's under the same headers (the library scopes both, `scoped`). Run:
  `pytest tests/test_visibility.py -q -k "folder"`. Expected: FAIL (the folders aren't listed with
  resources off).
- [ ] **Step 2: Write the sentence tests.** `test_the_inbox_row_names_check_mail_but_not_to_gemini_web`:
  as claude.ai, the `a2a://inbox` row of `resources/list` and of `list_resources` ends with
  `library.CHECK_MAIL`, and the registered `INBOX_DESCRIPTION` holds no `check-mail`; as Gemini on
  the web (`client_info` `Gemini`, `User-Agent: Google`), neither row, nor `read_resource`'s
  description, contains `check-mail`. Run: FAIL.
- [ ] **Step 3: Write the words tests.** In `test_a_web_client_is_known_by_what_it_says_of_itself`,
  add: for `gemini-web`, `"Hotline messages other agents." not in told["read_resource"]` (no
  appended instructions). Add `test_a_bad_tools_header_on_a_resource_call_is_refused_unlogged(caplog)`:
  a `read_resource` call with `Hotline-Tools: nonsense` on `VSCODE` raises with "Hotline-Tools must
  be" in its text, and no record at `ERROR`. The existing
  `test_the_resource_tools_say_what_the_instructions_would` holds the words and the prefix.
- [ ] **Step 4: Implement** design 5, 6 and 7. Run `pytest tests/test_visibility.py -q`: PASS.
- [ ] **Step 5: Regenerate** with `python scripts/generate_wiki.py`; the Tools page may now show
  Hotline's words for the two tools (the function runs with no request there too). Keep what the
  diff shows of this change only.
- [ ] **Step 6: Docs.** Take *(proposed)* and the Mismatch off MCP-46. `AGENTS.md:142` ends "never
  `a2a://agents`: each thing has one address in the texts, and an index is one every host reads as
  a file (MCP-20), though the folder's own reads as its index (kubed-mcp's SKL-18)." Add a Learned
  invariant: "**Hotline words kubed-mcp's resource tools only through `mcp.describe_resource_tools`**
  (`instructions.resource_tool_words_for`, MCP-46), never on a tool copy; `claude-ai` (`TELLS`)
  keeps kubed-mcp's words, and the Inbox row's `CHECK_MAIL` is added in `on_list_resources` for
  every client but `NO_PROMPTS`." In `wiki/Clients.md`'s new section: on claude.ai, attaching
  "Agents" or "Inbox" puts its list in the chat, and Gemini on the web finds its mail from the
  tools' words. Under `CHANGELOG.md`'s `[Unreleased]`, `### Added`: `- On claude.ai, attach "Agents"
  or "Inbox" to put its list in the chat.`
- [ ] **Step 7: Verify.** As task 1's step 8, `grep -rn "_described\|FOLDER" kubed/` finds nothing
  of the old filter, and model-docs' check shows nothing new against the base.

## After the release

Dr K attaches "Agents" and "Inbox" in a claude.ai chat and sees each list in the chat (#198's first
done-when), and asks Gemini on the web to check its mail. Neither can be run here.
