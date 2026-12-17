# Hotline

<!-- mcp-name: io.kubed/hotline -->

**One switchboard for every agent you run.** Talk A2A and MCP on the front, plug in any agentic backend on the back, and reach every agent through the same clean interface. 📞

[![🧪 Test](https://github.com/kubed-io/hotline/actions/workflows/test.yml/badge.svg)](https://github.com/kubed-io/hotline/actions/workflows/test.yml)
[![🧹 Lint](https://github.com/kubed-io/hotline/actions/workflows/lint.yml/badge.svg)](https://github.com/kubed-io/hotline/actions/workflows/lint.yml)
[![🛡️ Quality](https://github.com/kubed-io/hotline/actions/workflows/quality.yml/badge.svg)](https://github.com/kubed-io/hotline/actions/workflows/quality.yml)
[![🗿 Package](https://github.com/kubed-io/hotline/actions/workflows/package.yml/badge.svg)](https://github.com/kubed-io/hotline/actions/workflows/package.yml)
[![📸 Image](https://github.com/kubed-io/hotline/actions/workflows/image.yml/badge.svg)](https://github.com/kubed-io/hotline/actions/workflows/image.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/kubed-io/hotline?logo=github)](https://github.com/kubed-io/hotline/releases)
[![PyPI](https://img.shields.io/pypi/v/kubed-hotline?logo=pypi&logoColor=white)](https://pypi.org/project/kubed-hotline/)
[![Docker](https://img.shields.io/docker/v/kubed/hotline?sort=semver&logo=docker&logoColor=white&label=docker)](https://hub.docker.com/r/kubed/hotline)
[![MCP Registry](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fregistry.modelcontextprotocol.io%2Fv0.1%2Fservers%2Fio.kubed%252Fhotline%2Fversions%2Flatest&query=%24.server.version&label=MCP%20Registry)](https://registry.modelcontextprotocol.io/v0.1/servers/io.kubed%2Fhotline/versions/latest)
[![Python](https://img.shields.io/badge/Python-%E2%89%A53.11-3776ab?logo=python&logoColor=white)](pyproject.toml)

---

## ✨ What it does

- 🔌 **MCP and A2A 1.0 from one deployment.** MCP at `/mcp` (and stdio), an Agent Card and a JSON-RPC endpoint per agent.
- 🧩 **Pluggable backends.** n8n Agents and OpenAI-style Responses endpoints today, all normalised to A2A tasks.
- 📬 **Async by default.** A long turn returns a handle, then the answer; MCP-task clients never see the polling.
- 🏢 **Tenants.** `Hotline-Tenant` is a hard boundary: its own agents, mail, tasks and cards.
- 🪪 **Readable names.** Agents are `namespace/name`; callers name themselves with `Hotline-Agent` (`name` or `namespace/name`).
- 🧑‍💻 **Sessions join the pool.** A coding session or a CI job becomes an agent others can message.
- 🔭 **Cluster-ready.** Non-root image, `/started` `/health` `/ready` probes, Redis for several replicas, OpenAPI.

---

## 🚀 Quick start

```yaml
# config.yaml
backends:
- name: n8n
  kind: openai_responses
  url: https://agents.example.com/agent-webhook/{agent_id}/responses
  continuity: conversation
  auth:
    type: bearer
    token: {env: ASSISTANT_TOKEN}
agents:
- name: assistant
  description: General-purpose assistant.
  backend: n8n
  params: {agent_id: abc123}
```

```sh
docker run --rm -p 127.0.0.1:8000:8000 \
  -v "$PWD/config.yaml:/etc/hotline/config.yaml:ro" \
  -e CONFIG_FILE=/etc/hotline/config.yaml \
  -e A2A_PUBLIC_URL=http://127.0.0.1:8000 -e ASSISTANT_TOKEN \
  kubed/hotline:latest
```

Point an MCP client at `http://127.0.0.1:8000/mcp`, or an A2A client at
`http://127.0.0.1:8000/agents/assistant/.well-known/agent-card.json`. The image runs as UID 65534,
so the mounted file must be readable by it. A full example is in
[`examples/config.yaml`](examples/config.yaml); every setting has a flag and an env var
(`hotline --help`). Callers are self-declared, so deploy behind auth:
[Deployment](https://github.com/kubed-io/hotline/wiki/Deployment).

---

## 📦 Install

PyPI

```sh
pip install kubed-hotline
hotline
```

uvx

```sh
uvx kubed-hotline
```

Docker Hub

```sh
docker run -i --rm -e HOTLINE_BACKENDS -e HOTLINE_AGENTS kubed/hotline --transport stdio
```

MCP Registry · [io.kubed/hotline](https://registry.modelcontextprotocol.io/v0.1/servers/io.kubed%2Fhotline/versions/latest)

Set `HOTLINE_BACKENDS` and `HOTLINE_AGENTS` to the agents it fronts first. Settings and client
setup: [Installing](https://github.com/kubed-io/hotline/wiki/Installing).

---

## 🧰 Tools

| Tool | Does |
|---|---|
| `send_message` | Message an agent; get its answer, or a handle to a long turn; answer a task's inputs. The result ends with links to what to read next: the task while it works and, for a member with mail, `a2a://inbox/_next` with how many messages wait |
| `cancel_task` | Cancel a task. Listed only to a client without MCP tasks: one with them cancels with its own `tasks/cancel` |
| `join`, `leave` | For a client plugin's hooks: a session joins by its `member_id` and leaves offline with its record kept. Not for a model |

`Hotline-Tools: directory` (default) lists these, `agents` gives one tool per agent, `off` hides
them. `Hotline-Agents` picks which agents a caller sees, by name, glob or label. Reference:
[Tools](https://github.com/kubed-io/hotline/wiki/Tools).

## 📎 Resources

| Address | Is |
|---|---|
| `a2a://agents` | The agents you can message, with status, kind, labels and wake |
| `a2a://agents/{namespace}/{name}` | An agent's A2A Agent Card |
| `a2a://tasks/{task_id}?wait=30` | A task you sent, waiting for its next change |
| `a2a://inbox` | Your mail, oldest first, each row showing the sender and the task (members only, on the member headers) |
| `a2a://inbox/{message_id}` | One message |
| `a2a://inbox/_next` | Unlisted: the next message, acknowledging the one the last read gave; read it until `message` is null |

Reference: [Resources](https://github.com/kubed-io/hotline/wiki/Resources). The resource tools,
for clients that can't read resources, and the `Hotline-Resources` switch are
[`kubed-mcp`'s](https://github.com/kubed-io/quick-mcp/wiki/delivery).

---

## 🖥 Clients

Setup and quirks, one guide each:

- [Claude Code](https://github.com/kubed-io/hotline/wiki/Claude-Code)
- [Antigravity (agy)](https://github.com/kubed-io/hotline/wiki/Antigravity)
- [Codex](https://github.com/kubed-io/hotline/wiki/Codex)
- [n8n](https://github.com/kubed-io/hotline/wiki/n8n)
- [VS Code / Copilot](https://github.com/kubed-io/hotline/wiki/VS-Code-Copilot)
- [Cursor](https://github.com/kubed-io/hotline/wiki/Cursor)

Overview: [Clients](https://github.com/kubed-io/hotline/wiki/Clients).

## 📬 Members and mail

```sh
HOTLINE_URL=https://hotline.example.com hotline member join --name reviewer --label team=docs
```

A session or job joins as `<namespace>/<name>` and shows up in `a2a://agents`, `GET /agents` and as
an Agent Card. `--accepts` says who may send to it; anyone else is told it does not exist. `take`
reads its mail and `ack` clears it. `send` answers: there is no reply, an answer is a message. More: [Architecture](https://github.com/kubed-io/hotline/wiki/Architecture) and the
[Specification](https://github.com/kubed-io/hotline/wiki/Specification).

---

## 🔜 Next

Decided, not built yet:

- **Claude Code: one new tool.** The hotline plugin adds a wrapped `send_message` that sends as
  the chat; its hooks join the chat and bring its mail in (issue #19).
- Wakes, the bus, and hooks for Antigravity and Codex.

---

## 📚 Where next

- [The wiki](https://github.com/kubed-io/hotline/wiki): [Installing](https://github.com/kubed-io/hotline/wiki/Installing), [Clients](https://github.com/kubed-io/hotline/wiki/Clients), [Configuration](https://github.com/kubed-io/hotline/wiki/Configuration), [Deployment](https://github.com/kubed-io/hotline/wiki/Deployment), [Endpoints](https://github.com/kubed-io/hotline/wiki/Endpoints), [Architecture](https://github.com/kubed-io/hotline/wiki/Architecture).
- Built on [`kubed-mcp`](https://github.com/kubed-io/quick-mcp/wiki): [config](https://github.com/kubed-io/quick-mcp/wiki/config), [gateway](https://github.com/kubed-io/quick-mcp/wiki/gateway), [store](https://github.com/kubed-io/quick-mcp/wiki/store), [queue](https://github.com/kubed-io/quick-mcp/wiki/queue).
- [CONTRIBUTING.md](CONTRIBUTING.md) · [AGENTS.md](AGENTS.md) · [CHANGELOG.md](CHANGELOG.md)

## 📜 Licence

MIT. See [LICENSE](LICENSE).
