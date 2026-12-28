# kagent's approvals over the `a2a` backend: Implementation Plan (#202)

> **History.** Planned on 2026-12-28 on the branch `issue-202`, against `issue-169`, from #202's
> spec, which the agent of epic #169 approved for Dr K
> (https://github.com/kubed-io/hotline/issues/169#issuecomment-8139963564). #202 is in wave 3 of the
> epic's plan (`2026-12-27-agents-on-other-servers.md`, decision 9). It builds on #24
> (`2026-12-28-the-a2a-backend.md`): the `a2a` backend, its card cache and its mapping.
>
> This plan's commit rewrites BCK-30 in the wiki, still *(proposed)*, as the approval asked:
> `nested` is a block on a request, read by its `type`, and the prompt names the subagent, a name
> that is plain text with its control characters taken out and redacted with the prompt (BCK-15).
> It also writes BCK-24's capability sentence as intended (`approvals` `true`, with a Mismatch).
>
> kagent's own source was read on 2026-12-28 (`go/api/a2a/hitl.go` on `main`), and it settles two
> details the docs leave open, written into BCK-30 here:
> - a nested tool approval is decided on the `nested` block's own `tools`, not the request's
>   (`ValidateToolApprovalResponse`), while an `ask_user_response` carries the request's own `id`;
> - kagent refuses an approval that carries a `rejection_reason`, so the reason goes with a
>   rejection only.
>
> After the docs editor's check, this plan also writes into BCK-30: a card whose `capabilities`
> doesn't parse declares nothing and is still read; the names a prompt quotes lose their format
> characters (`Cf`, the bidi overrides) as well as their control characters (`Cc`); a tool approval
> with a tool that carries `url_elicitation` is the generic question, since approving it would say
> the person finished a URL they never saw (the epic's decision 9 has kagent send a URL elicitation
> as `AUTH_REQUIRED`); and Hotline adds neither chain id, while an entry's `headers` stay the
> operator's. BCK-30's own copy of the capability went, as BCK-24 and DOM-3 say it.
>
> The issue's sketch had six tasks. This plan has four: the card's extensions and the bad
> interface URL go with the activation, as all three are the card's, and the docs go with the
> task that builds the last of BCK-30.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** kagent's tool approvals and `ask_user` questions reach a caller as Hotline's own
approvals and questions, and the caller's answers go back to kagent as kagent expects them.

**Architecture:** A new pure module, `kubed/hotline/backends/a2a_hitl.py`, reads a pause's
payload into pending inputs and builds the response. `a2a.py` activates the extension from the
card, holds partial answers in `backend_state["pause"]`, and sends the one response.
`a2a_mapping.result_of` reads the payload only from the answer to a request that activated the
extension.

**Tech Stack:** Python 3.11+, httpx2, anyio, pydantic, pytest.

**Spec:** the wiki's `superpowers/specs/backends.md` (BCK-30; BCK-24's *(proposed)* clause and its
capability sentence) and `domain.md` (DOM-3's *(proposed)* clause). BCK-12, BCK-15, BCK-25, BCK-26
and BCK-38 are built, and this plan keeps them true.

The tasks share interfaces closely, so build them in order. Each is small enough to build without
subagents.

---

## Design

1. **The pause module** (BCK-30). `kubed/hotline/backends/a2a_hitl.py` is pure: no I/O, no
   config. It holds:
   - `HITL = "https://kagent.dev/extensions/hitl/v1"` and `HUMAN_INPUT = "Human input supplied"`;
   - the payload models, lenient as `wire.Wire` is (unknown fields ignored);
   - `pause_of(payload: Any) -> Pause | None`, None for a payload that doesn't parse or has
     another `type`;
   - `response_of(pause: Mapping[str, Any]) -> dict[str, Any]`, the `metadata[HITL]` value of the
     completing message;
   - the prompt texts (decision 5).

   `Pause` is a frozen dataclass: `inputs: list[PendingInput]` and `state: dict[str, Any]`, the
   JSON that goes into `backend_state["pause"]`.
2. **What a pause keeps** in `backend_state["pause"]`, set by `_task_result` when it reads one:
   `{"kind": "tools" | "questions", "id": <request id, questions only>, "ids": [<input ids in the
   pause's order>], "held": {}}`. `held` maps an input id to `{"value": <bool | str>, "reason":
   <str, a rejected approval's only>}`. The tool names and `args` are not kept there: the inputs'
   `metadata` holds them, redacted. `"pause"` joins `a2a_mapping._TASK_KEYS`, so every fresh answer
   of the remote, a `Message` or a `Task`, drops it, and only a new pause writes it again (BCK-30:
   held answers belong to their pause).
3. **Activation** (BCK-25, BCK-30). `A2ABackend._held_card(agent) -> RemoteCard` is today's cache
   in `interface()`, which becomes `_taken(await self._held_card(agent))`. `_rpc` takes the card
   once, picks the interface from it, and adds `A2A-Extensions: <HITL>` to `ours` when
   `card.declares(HITL)`, so it wins over an entry's `headers` key as the other headers do. It
   returns `Answered(result: Any, activated: tuple[str, ...])`, a `NamedTuple`, and `send`,
   `answer` and `check` pass `activated` on to `result_of`. A stranger's interface gets the header
   too: it carries no credential.
4. **Reading** (BCK-26, BCK-30). `result_of(answer, prior, *, activated: Collection[str] = ())`.
   `_task_result`'s `INPUT_REQUIRED` branch calls `pause_of` on
   `task.status.message.metadata[HITL]` only when `HITL in activated`; a `Pause` gives its inputs
   and `state["pause"]`, and None keeps today's one `REPLY` question. A payload doesn't parse when
   any of these holds: the tools it decides on (`nested.tools` when the block is there, else its
   own `tools`) absent or empty, one of them without a non-empty string `id` or `name`, two with one
   `id`, `args` present and not an object, a tool carrying `url_elicitation` (BCK-30), `questions`
   absent or empty, a question that isn't a string, `choices` that aren't strings, or an
   `ask_user_request` without a non-empty `id`. With `nested`, the request's own `tools` are not
   read. `hint` and `call_id` are read nowhere: no prompt needs them, and the response names a
   tool by its `id`.
5. **The prompts**, `a2a_hitl`'s constants. `{asker}` is `the agent`, or with `nested`, `the
   agent's subagent {subagent}` (`the agent's subagent` when the name is empty once cleaned).
   - `ASKS_TOOL = "{asker} asks to run the tool {name} with {args}"`, `{args}` being
     `json.dumps(args, ensure_ascii=False)`, shown when that is at most `ARGS_SHOWN = 2000`
     characters;
   - `ASKS_TOOL_LONG = "{asker} asks to run the tool {name}; its arguments are in this input's
     metadata"`;
   - a question's prompt is its `question`, with ` (choices: a, b)` after it when it is open and
     has choices, and `{asker} asks: ` before it when nested.

   A tool's `metadata` is `{"name": <name as given>, "args": <args, or {}>}`: data, not prose. A
   name a prompt quotes goes through `_plain(text) -> str`, which drops every character whose
   Unicode category is `Cc` or `Cf` (BCK-30). A question's text and its choices are the remote's
   words, shown as given, as BCK-26's status text is. The hub's `_redacted` takes the secrets out of every prompt and `metadata` (BCK-15):
   the backend redacts nothing itself.
6. **Answering** (BCK-12, BCK-30). `answer` takes the pause path when `backend_state` has
   `"pause"`, and today's `REPLY` path otherwise. Before any request, an id that isn't pending or
   isn't one of the pause's `ids` raises `UnknownInputError`. The given answers join `held`, each
   `False` approval with `reason` when `reason` is a non-empty string: one call's reason goes with
   each approval that call rejects, as MCP-35 makes the message the reason of a `false` approval.
   While an id of the pause has no answer, `answer` sends nothing and returns `input_required` with
   the task's pending inputs less the answered ones, `backend_state` with the new `held`, the prior
   `cursor`, and no message, artifacts or `status_message`.
   Once all have one, it sends one `SendMessage` through `_send_message(..., hitl=response_of(...))`,
   which adds `"extensions": [HITL]` and `"metadata": {HITL: ...}` to the message, with the text
   part `HUMAN_INPUT`, `taskId` and `contextId` as BCK-26 sends them, and the request's `metadata`
   only as BCK-38 allows. `approvals` keep the pause's order; `rejection_reason` is written only on
   `approved: false` with a held reason. Each `ask_user_response` answer is `[value]`.
7. **A partial answer runs under the hub as any answer does.** It is a turn that sends nothing;
   the hub replaces `pending_inputs` with the ones returned and arms their `input:` timers. A
   cancel during a held pause still sends `CancelTask`: `remote_state` is `INPUT_REQUIRED`, which
   isn't terminal. Nothing in the hub changes. On path A one form answers every pending input at
   once (MCP-15), so a pause there is answered whole, and `Answered: inputs={...}` lists all of it.
   A card read again between the pause and its answer that no longer declares the extension leaves
   the response without `A2A-Extensions`; kagent's cards don't drop it, and this plan accepts that.
8. **The card** (BCK-24). `wire.RemoteCard` gains `capabilities: RemoteCapabilities` with
   `extensions: list[RemoteExtension]` (`uri: str`), each defaulting to empty, and
   `declares(uri: str) -> bool`. A `capabilities` that doesn't parse is read as empty
   (`field_validator(mode="wrap")`), so it never makes a card unread. `_taken` skips an interface
   whose `url` fails `_usable(url) -> bool`: `urlsplit` gives `http` or `https` and a host, and
   neither `urlsplit(url).port` nor `httpx2.URL(url)` raises.

### What each task must pass

- `ruff check .`
- `ruff format --check .`
- `pytest`
- `python scripts/generate_wiki.py --check`
- `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`: no route or config
  changes, so `generated/` stays as it is.
- model-docs' check (`python3 <model-docs>/scripts/check.py wiki/superpowers/specs`, the script of
  the ultrapowers plugin's `skills/model-docs`): `ok`, or only the four `Specification.md` link
  findings the base has.

## Global Constraints

- Python 3.11 floor: no 3.12+ syntax.
- The mock's bodies are literal ProtoJSON, the extension's URI written out in `tests/mock_a2a.py`,
  never imported from `a2a_hitl`, so a drifted constant fails a test.
- A backend module imports `domain.identity` inside the function that needs it (AGENTS.md).
- Hotline adds neither `x-kagent-parent-context-id` nor `x-kagent-root-context-id` (BCK-30).
- No task changes a file under `.github/`.

## Review Focus

1. **A card whose `capabilities` doesn't parse** (`"extensions": "hitl"`): the card is still read,
   declares nothing, and its pause is one `reply` question (Task 1).
2. **A pause first seen by a check**: `GetTask` sends `A2A-Extensions` too, and its
   `INPUT_REQUIRED` answer is read into inputs as a send's is (Task 2).
3. **kagent's `url_elicitation_request`**: one `reply` question with the status text, never a
   failed turn (Task 2).
4. **An approval given `true` with a message**: no `rejection_reason` is sent, since kagent refuses
   the response (Task 3).
5. **An input answered by a partial answer and then named again**: `UnknownInputError` before any
   request, and nothing held changes (Task 3).

---

### Task 1: The card's extensions, its usable interfaces, and activation

Builds BCK-24's *(proposed)* clause on an interface `url`, and BCK-30's activation.

**Files:**
- Modify: `kubed/hotline/a2a/wire.py` (`RemoteCard`, about line 142)
- Create: `kubed/hotline/backends/a2a_hitl.py` (only `HITL` in this task)
- Modify: `kubed/hotline/backends/a2a.py` (`_taken`, `interface`, `_rpc`, `send`, `check`,
  `_send_message`)
- Modify: `kubed/hotline/backends/a2a_mapping.py` (`result_of` takes `activated`, unused yet)
- Modify: `tests/mock_a2a.py`
- Modify: `wiki/superpowers/specs/backends.md` (BCK-24's clause)
- Test: `tests/test_backend_a2a_card.py`, `tests/test_backend_a2a_send.py`

**Interfaces:**
- Produces: `wire.RemoteExtension`, `wire.RemoteCapabilities`, `RemoteCard.capabilities`,
  `RemoteCard.declares(uri: str) -> bool`; `a2a_hitl.HITL`; `A2ABackend._held_card(agent) ->
  RemoteCard`; `a2a.Answered(result, activated)`; `result_of(answer, prior, *, activated=())`.
- Produces in `tests/mock_a2a.py`: `HITL_URI` (the URI written out) and `HITL_CARD`, `CARD` whose
  `capabilities.extensions` lists `{"uri": HITL_URI, "description": ...}`. `CARD` stays as it is.

`_held_card` is the cache; `_card` stays the one `GET` it calls.

**Seams:** `A2ABackend.send` and `A2ABackend.check` against `A2AMock`. Their tests catch a header
sent where the card declares nothing, a header an entry's `headers` overrides, and an unusable URL
that reaches httpx2. They miss what the payload says (Task 2).

- [ ] **Step 1: Write the failing tests**
  - `test_a_card_whose_interface_url_is_unusable_fails_with_bck_24s_text`, parametrised over
    `"/kagent/api/a2a/"`, `"ftp://gateway.example.com/a2a"`, `"https://[gateway"` and
    `"https:///a2a"`: `send` fails with `the agent's card offers no A2A 1.0 JSON-RPC interface
    (offered: JSONRPC 1.0)`, and `mock.seen == []`.
  - `test_an_unusable_interface_is_skipped_for_the_next`: the bad one first, a good one second: the
    send reaches the second.
  - `test_a_card_whose_capabilities_dont_parse_is_still_read` (Review Focus 1):
    `"capabilities": {"extensions": "hitl"}` sends, with no `a2a-extensions` header.
  - `test_a_card_that_declares_the_extension_has_it_activated`: on `HITL_CARD`, both the
    `SendMessage` and a following `GetTask` carry `a2a-extensions: https://kagent.dev/extensions/hitl/v1`.
  - `test_a_card_that_declares_nothing_activates_nothing`: on `CARD`, no `a2a-extensions` header.
  - `test_an_a2a_extensions_header_key_does_not_win`: an entry whose `headers` has
    `A2A-Extensions: other` sends only the URI, once.
  - `test_no_call_chain_id_is_sent`: with `KAGENT`'s headers, no request carries
    `x-kagent-parent-context-id` or `x-kagent-root-context-id`.
- [ ] **Step 2: Run them to see them fail**: `pytest tests/test_backend_a2a_card.py tests/test_backend_a2a_send.py -v`.
- [ ] **Step 3: Implement** decisions 3 and 8.
- [ ] **Step 4: Take BCK-24's interface-URL clause's *(proposed)* off** in
  `wiki/superpowers/specs/backends.md`.
- [ ] **Step 5: Run** the checks of *What each task must pass*.

### Task 2: Reading a pause into inputs

Builds BCK-30's reading: tools, questions, `nested`, the names and the fallbacks.

**Files:**
- Modify: `kubed/hotline/backends/a2a_hitl.py` (decisions 1, 4, 5)
- Modify: `kubed/hotline/backends/a2a_mapping.py` (`_task_result`, `_TASK_KEYS`)
- Modify: `tests/mock_a2a.py`
- Test: `tests/test_backend_a2a_pause.py` (new)

**Interfaces:**
- Consumes: Task 1's `HITL`, `Answered.activated`, `result_of(..., activated=)`.
- Produces: `a2a_hitl.Pause`, `pause_of`, `ASKS_TOOL`, `ASKS_TOOL_LONG`, `ARGS_SHOWN`; the
  `backend_state["pause"]` shape of decision 2.
- Produces in `tests/mock_a2a.py`: `paused(payload, words="I need your approval", state=
  "INPUT_REQUIRED") -> dict`, an answer whose task's status message lists the extension in
  `extensions` and holds `payload` under `metadata[HITL_URI]`; `bare_paused(...)` as `bare` is to
  `task`.

**Seams:** `A2ABackend.send` and `A2ABackend.check` against `A2AMock`, read through the returned
`TurnResult` (`pending_inputs`, `backend_state`). They catch a wrong id, kind, option or prompt, a
cut argument list, and a payload read from an answer that didn't activate it. They miss BCK-15's
redaction, which is the hub's (Task 4).

- [ ] **Step 1: Write the failing tests**
  - `test_two_tools_are_two_approvals`: tools `call-1` (`kubectl_delete`, `{"ns": "dev"}`) and
    `call-2`: two `approval` inputs, ids `call-1`, `call-2`; the first's prompt is `the agent asks
    to run the tool kubectl_delete with {"ns": "dev"}` and its `metadata` is `{"name":
    "kubectl_delete", "args": {"ns": "dev"}}`; `backend_state["pause"] == {"kind": "tools", "ids":
    ["call-1", "call-2"], "held": {}}`.
  - `test_long_args_are_not_cut_and_are_in_metadata`: args whose JSON is 2001 characters: the
    prompt is `ASKS_TOOL_LONG`'s, holds none of them, and `metadata["args"]` is them whole; at 2000
    characters the prompt holds them.
  - `test_questions_are_options_or_open`: `id` `q-7`, a single-choice question (`["us-east-1",
    "eu-west-1"]`), a `multiple` one, and one with no `choices`: ids `q-7:1`, `q-7:2`, `q-7:3`;
    the first has those `options`; the second is open, its prompt ending ` (choices: a, b)`; the
    third is open, its prompt the question.
  - `test_a_nested_approval_is_read_by_its_type_and_names_the_subagent`: `type`
    `tool_approval_request`, request `tools` `[call-1]`, `nested` `{"subagent_name": "k8s-agent",
    "tools": [child-1]}`: one input, `child-1`, whose prompt starts `the agent's subagent k8s-agent
    asks to run the tool`.
  - `test_a_nested_question_names_the_subagent`: its prompt starts `the agent's subagent
    k8s-agent asks: `, and its id is the request's `id` with `:1`.
  - `test_a_subagents_name_is_plain_text`: `subagent_name` `"k8s\x1b[31m-agent\u202e"` is shown as
    `k8s[31m-agent`; a tool `name` likewise; a `subagent_name` of only `"\x07"` gives `the
    agent's subagent asks`.
  - `test_a_pause_first_seen_by_a_check_is_read` (Review Focus 2): `GetTask` answers
    `bare_paused(...)`: the inputs are the tools'.
  - `test_other_payloads_are_one_reply_question`, parametrised: `type` `url_elicitation_request`
    (Review Focus 3), an unknown `type`, a payload that is a string, `tools: []`, a tool without
    `id`, two tools with one `id`, `args` a list, a tool carrying `url_elicitation`, `questions:
    []`, an `ask_user_request` without `id`, and a nested approval whose block has no `tools`: one `reply` question whose prompt is
    the status text, and no `"pause"` in `backend_state`.
  - `test_a_payload_without_activation_is_one_reply_question`: on `CARD`, a `paused(...)` answer
    gives one `reply` question.
  - `test_a_fresh_answer_drops_the_pause`: a `backend_state` with `"pause"`, then a send answered
    `task("COMPLETED")` and one answered `said(...)`: neither result's `backend_state` has
    `"pause"`.
- [ ] **Step 2: Run them to see them fail**: `pytest tests/test_backend_a2a_pause.py -v`.
- [ ] **Step 3: Implement** decisions 1, 2, 4 and 5 (`pause_of`, `Pause`, `_plain`, the texts,
  `_task_result`'s branch, `"pause"` in `_TASK_KEYS`, whose comment then says they are the keys a
  fresh answer of the remote replaces).
- [ ] **Step 4: Run** the checks of *What each task must pass*.

### Task 3: Holding answers and sending the one response

Builds BCK-30's answers.

**Files:**
- Modify: `kubed/hotline/backends/a2a_hitl.py` (`response_of`, `HUMAN_INPUT`)
- Modify: `kubed/hotline/backends/a2a.py` (`answer`, `_send_message`)
- Test: `tests/test_backend_a2a_answer.py`

**Interfaces:**
- Consumes: Task 2's `backend_state["pause"]` and `Pause`.
- Produces: `a2a_hitl.response_of(pause) -> dict[str, Any]`, `HUMAN_INPUT`;
  `_send_message(agent, task, text, *, on=None, hitl: dict[str, Any] | None = None)`.

**Seams:** `A2ABackend.answer` against `A2AMock`, given a `FakeTask` whose `backend_state` and
`pending_inputs` are a read pause's (built by `send` on a `paused(...)` answer, so the test never
writes the shape by hand). They catch a request on a partial answer, a lost reason, a reason on an
approval, the wrong order, and a message without `extensions`.

- [ ] **Step 1: Write the failing tests**
  - `test_two_tools_two_answers`: `{"call-1": False}` with reason `"out of scope"`: no request,
    `state` `input_required`, `pending_inputs` only `call-2`, `held` has `call-1`'s value and
    reason. Then `{"call-2": True}` on that result: exactly one `SendMessage`, whose message's
    `metadata` is `{HITL_URI: {"type": "tool_approval_response", "approvals": [{"id": "call-1",
    "approved": False, "rejection_reason": "out of scope"}, {"id": "call-2", "approved": True}]}}`.
  - `test_the_response_has_kagents_shape`: the message has `"extensions": [HITL_URI]`, `parts ==
    [{"text": "Human input supplied"}]`, `taskId` `rt-1` and `contextId` `rc-1`; with `sender:
    true`, the request's `metadata` is `{"hotline_sender": "default/alice"}` and nothing else.
  - `test_an_approval_carries_no_reason` (Review Focus 4): `{"call-1": True, "call-2": True}` with
    reason `"go"`: no `rejection_reason` anywhere.
  - `test_questions_are_answered_in_their_order`: answers given `q-7:3`, `q-7:1`, `q-7:2` in one
    call: `{"type": "ask_user_response", "id": "q-7", "answers": [{"answer": ["us-east-1"]},
    {"answer": ["b"]}, {"answer": ["prod"]}]}`.
  - `test_a_nested_approval_is_answered_by_its_tools_ids`: `approvals` names `child-1`.
  - `test_an_input_named_again_is_refused` (Review Focus 5): after a partial `{"call-1": False}`,
    `{"call-1": True}` raises `UnknownInputError`, and `mock.seen == []`.
  - `test_an_unknown_input_is_refused_before_any_request`: `{"nope": True}`.
  - `test_the_completing_answer_maps_as_a_send`: the remote answers `task("COMPLETED", "done")`:
    the result is `completed`, `done`, and its `backend_state` has no `"pause"`.
  - The existing `reply` tests stay as they are.
- [ ] **Step 2: Run them to see them fail**: `pytest tests/test_backend_a2a_answer.py -v`.
- [ ] **Step 3: Implement** decision 6.
- [ ] **Step 4: Run** the checks of *What each task must pass*.

### Task 4: The capability, end to end, and the docs

Builds DOM-3's clause and the last of BCK-30.

**Files:**
- Modify: `kubed/hotline/backends/a2a.py` (`capabilities`, line 218-219)
- Modify: `tests/test_backend_a2a_config.py:41`
- Test: `tests/test_a2a_backend_e2e.py`
- Modify: `wiki/superpowers/specs/backends.md`, `wiki/superpowers/specs/domain.md`
- Modify: `wiki/Fronting-Agents.md` (lines 193-201)
- Modify: `CHANGELOG.md`, `AGENTS.md`

**Interfaces:**
- Consumes: Tasks 1 to 3.

**Seams:** MCP's `send_message` on path B through `tests/served.py`'s `serving`, against
`A2AMock` with `HITL_CARD`, and `GET /agents`. They catch what the hub does with a partial answer
(no message, inputs replaced, the reason taken from `message`), BCK-15's redaction of a prompt and
`metadata`, and the capability a caller is shown. `test_backend_a2a_config.py`'s assertion changes
with the capability.

- [ ] **Step 1: Write the failing tests**
  - `test_an_mcp_caller_answers_a_kagent_approval`: `SendMessage` answers `paused(...)` with tools
    `call-1` and `call-2`, then `task("COMPLETED", "deleted")`. The caller sends, answers
    `inputs={"call-1": False}` with `message="out of scope"` (still `input_required`, only `call-2`
    pending, and still one request seen), then `inputs={"call-2": True}`: `completed`, `deleted`, and the
    remote saw one response with `call-1`'s `rejection_reason` `"out of scope"`.
  - `test_a_secret_in_args_is_redacted_from_prompt_and_metadata`: a nested tool approval whose
    block's `subagent_name` holds `kagent-token` (the entry's token), and whose two `tools` hold it
    in their `args`, one's JSON short and one's longer than 2000 characters: the view's pending inputs and an
    `a2a://tasks/` read show `kagent-token` in no `prompt` and no `metadata`, and the long one's
    prompt is `ASKS_TOOL_LONG`'s.
  - `test_a_kagent_agent_shows_approvals`: `GET /agents` lists `kagent/foo` with
    `capabilities.approvals` `true`.
  - `tests/test_backend_a2a_config.py:41` asserts `approvals is True`.
- [ ] **Step 2: Run them to see them fail**: `pytest tests/test_a2a_backend_e2e.py tests/test_backend_a2a_config.py -v`.
- [ ] **Step 3: Implement**: `capabilities = AgentCapabilities(approvals=True)`, and the comment
  above it goes.
- [ ] **Step 4: Take the marks off.** In `backends.md`: BCK-30's *(proposed)*, and BCK-24's
  capability sentence's *(proposed)* and its Mismatch. In `domain.md`: DOM-3's *(proposed)*.
- [ ] **Step 5: The docs.**
  - `wiki/Fronting-Agents.md`: the **Questions** bullet says that an agent whose card declares
    kagent's extension asks its tool approvals as approvals and its `ask_user` questions as
    questions, a nested one naming its subagent, and that the answers go back once every input of
    the pause has one. The sentence "kagent's own approvals are not offered yet: its agents show
    `approvals: false`" goes, and the rules sentence names BCK-30 too.
  - `CHANGELOG.md` `[Unreleased]` `### Added`: "kagent's tool approvals and questions can be
    answered through Hotline."
  - `AGENTS.md`, the layout table's `a2a.py` row names `a2a_hitl.py` (kagent's pause, BCK-30), and
    a Learned invariant: **kagent's held answers belong to one pause** (BCK-30). The `a2a` backend
    keeps a pause and its held answers only in `backend_state["pause"]`, a key of
    `a2a_mapping._TASK_KEYS`, so every fresh answer of the remote drops them. `answer` sends nothing
    until each id of the pause has an answer. A payload is read only from the answer to a request
    that activated the extension (`Answered.activated`). `rejection_reason` goes with a rejection
    only.
- [ ] **Step 6: Run** the checks of *What each task must pass*.
