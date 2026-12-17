# 📞 Hotline

<!-- mcp-name: io.kubed/hotline -->

**The switchboard for your agents.** Hotline puts your [n8n][] agents and any OpenAI-style
[Responses API][] endpoint behind one address, as [A2A][] agents with their own Agent Cards and as
[MCP][] tools. Your coding sessions and CI jobs join the same directory, so a person, an agent or a
workflow can message them by name, and they pick up their mail when they're ready.

[![🧪 Test](https://github.com/kubed-io/hotline/actions/workflows/test.yml/badge.svg)](https://github.com/kubed-io/hotline/actions/workflows/test.yml)
[![🧹 Lint](https://github.com/kubed-io/hotline/actions/workflows/lint.yml/badge.svg)](https://github.com/kubed-io/hotline/actions/workflows/lint.yml)
[![🛡️ Quality](https://github.com/kubed-io/hotline/actions/workflows/quality.yml/badge.svg)](https://github.com/kubed-io/hotline/actions/workflows/quality.yml)
[![🗿 Package](https://github.com/kubed-io/hotline/actions/workflows/package.yml/badge.svg)](https://github.com/kubed-io/hotline/actions/workflows/package.yml)
[![📸 Image](https://github.com/kubed-io/hotline/actions/workflows/image.yml/badge.svg)](https://github.com/kubed-io/hotline/actions/workflows/image.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://github.com/kubed-io/hotline/blob/main/LICENSE)
[![Release](https://img.shields.io/github/v/release/kubed-io/hotline?logo=github)](https://github.com/kubed-io/hotline/releases)
[![PyPI](https://img.shields.io/pypi/v/kubed-hotline?logo=pypi&logoColor=white)](https://pypi.org/project/kubed-hotline/)
[![Docker](https://img.shields.io/docker/v/kubed/hotline?sort=semver&logo=docker&logoColor=white&label=docker)](https://hub.docker.com/r/kubed/hotline)
[![MCP Registry](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fregistry.modelcontextprotocol.io%2Fv0.1%2Fservers%2Fio.kubed%252Fhotline%2Fversions%2Flatest&query=%24.server.version&label=MCP%20Registry)](https://registry.modelcontextprotocol.io/v0.1/servers/io.kubed%2Fhotline/versions/latest)
[![Python](https://img.shields.io/badge/Python-%E2%89%A53.11-3776ab?logo=python&logoColor=white)](https://github.com/kubed-io/hotline/blob/main/pyproject.toml)

---

## 🔌 Your agents, reachable over MCP and A2A

Name a backend once and list the agents behind it. Each one gets an A2A Agent Card and a
[JSON-RPC][] endpoint of its own, and shows up in the directory MCP clients read. A coding
agent calls it with `send_message`, an A2A client sends it a message, and both reach the same n8n
Agent:

```yaml
backends:
- name: n8n
  kind: openai_responses
  url: https://n8n.example.com/agent-webhook/{agent_id}/responses
  approvals_url: https://n8n.example.com/agent-webhook/{agent_id}/approvals
  continuity: conversation
  auth:
    type: bearer
    token:
      env: N8N_AGENT_TOKEN
agents:
- name: triage
  description: Sorts incoming support mail.
  backend: n8n
  params:
    agent_id: abc123
```

One backend entry serves as many agents as you list. The same `openai_responses` kind talks to
OpenAI's own Responses API and gateways that speak it, and a Python package of your own can add
a new kind of backend without touching Hotline.

📖 [Fronting agents][wiki-fronting-agents] · [Configuration][wiki-configuration]

---

## 📬 Sessions and jobs that get mail

Run `hotline member join` in a terminal or a CI job, and it becomes an agent in the directory with
an inbox. Anyone allowed to reach it can send it a message, and the mail waits until it's taken. To
try it with the package installed, point `HOTLINE_URL` at your Hotline:

```sh
export HOTLINE_URL=https://hotline.example.com
hotline member join --name reviewer --env-file member.env
set -a; . ./member.env; set +a
hotline member take
```

The address is `<namespace>/reviewer`. The namespace is `HOTLINE_NAMESPACE` if you set it, else the
name of the git repository you're in, else the current folder's name; `--namespace` picks one.
`take` prints each waiting message as one JSON line, with who sent it:

```json
{"id": "1797550742512-0", "from": "a2a", "task_id": "tsk_66e4…", "context_id": "ctx_a722…", "text": "Can you review PR 12?"}
```

`hotline member send a2a "Looks good, approved."` answers it, and the asker's task completes with
your text. `--accepts` limits who may write to you; anyone else is told you don't exist. A
[Claude Code][] session can join and read its mail on its own, through `hotline hook claude`.

📖 [Members and mail][wiki-members] · [Clients][wiki-clients]

---

## ⏳ Long turns hand back a task, then the answer

An agent that takes ten minutes doesn't time your client out. `send_message` waits 30 seconds by
default, then returns the task still working, with its address:

```text
a2a://tasks/tsk_9f1c…?wait=30
```

Read it and the read returns the moment the task changes, or after 30 seconds. A client that
speaks MCP tasks, such as Claude Code, gets the turn as a task instead and never reads that
address. Over A2A the same turn streams, or is fetched with `GetTask`.

📖 [Tools][wiki-tools] · [Resources][wiki-resources]

---

## ✅ Approvals come back as questions you answer

When an n8n Agent stops to ask before it runs a tool, the task waits for input and its status says
how to answer:

```text
Waiting for input: call send_message(to='deployer', task_id='tsk_…', inputs={'<id>': true|false}); a reply without inputs accepts them all.
```

Approve one call and reject another in the same answer, with a reason for the rejection. Hotline
posts your answers to n8n and the agent carries on.

📖 [Fronting agents][wiki-fronting-agents-approvals]

---

## 🏢 Tenants that keep things apart

Send `Hotline-Tenant: work` on one connection and `Hotline-Tenant: personal` on another. Each
tenant has its own directory, mail and tasks, and nothing crosses between them. Inside a tenant, a
selection narrows what one caller sees, and an accept list says who may reach an agent:

```text
Hotline-Agents: */cluster-*;label:team=docs
```

A deployment that never names a tenant works in one called `default`.

📖 [Tenants and selections][wiki-tenants]

---

## 🔭 Ready for a cluster

The image runs as a non-root user and answers `/started`, `/health` and `/ready` for its probes.
Set `STORE_ENGINE=redis` and `REDIS_HOST` on every replica, and a task started on one replica is
read and cancelled from any other. A running server publishes its HTTP routes as an
[OpenAPI][] document at `/openapi.yaml`. Hotline believes the name a caller gives, so put it behind
a gateway that checks who's calling.

📖 [Deployment][wiki-deployment] · [Endpoints][wiki-endpoints]

---

## 📦 Install

[PyPI][pypi-project]

```sh
pip install kubed-hotline
hotline
```

[uvx][]

```sh
uvx kubed-hotline
```

[Docker Hub][docker-hub-image]

```sh
docker run -i --rm -e HOTLINE_BACKENDS -e HOTLINE_AGENTS -e ASSISTANT_TOKEN kubed/hotline --transport stdio
```

[MCP Registry][] · [io.kubed/hotline][registry-entry]

Each one starts an MCP server on stdio. It fronts no agent until you set `HOTLINE_BACKENDS` and
`HOTLINE_AGENTS`, and the token their entries read (here `ASSISTANT_TOKEN`): [Installing][wiki-installing]
has a setup to paste. With no tag, Docker pulls the newest build of `main`. To run a release, add
the tag from the [Releases][releases] page, as in `kubed/hotline:v<version>`.

---

## 🚀 Quick start

You need [uv][uvx]. Save this as `config.yaml`. It fronts one agent at a placeholder address, so the
server starts and lists it before you have a real one:

```yaml
backends:
- name: n8n
  kind: openai_responses
  url: https://agents.example.com/agent-webhook/{agent_id}/responses
  continuity: conversation
  auth:
    type: bearer
    token:
      env: ASSISTANT_TOKEN
agents:
- name: assistant
  description: General-purpose assistant.
  backend: n8n
  params:
    agent_id: abc123
```

The config reads its token from `ASSISTANT_TOKEN`, so set that first. Any value starts the server:

```sh
export ASSISTANT_TOKEN=replace-me
uvx kubed-hotline --config-file config.yaml --transport http
```

Hotline listens on `http://127.0.0.1:8000`. Point an MCP client at `http://127.0.0.1:8000/mcp`, or
an A2A client at `http://127.0.0.1:8000/agents/assistant/.well-known/agent-card.json`. From a
second terminal, message the agent over A2A:

```sh
curl -s http://127.0.0.1:8000/agents/default/assistant/a2a \
  -H 'A2A-Version: 1.0' -H 'Content-Type: application/json' \
  -d '{"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": {"role": "ROLE_USER", "messageId": "m1", "parts": [{"text": "Hello"}]}}}'
```

Until `url` points at a real agent, the task ends `TASK_STATE_FAILED` with `could not reach the
agent`. To get an answer, put in your n8n Agent's webhook Responses URL and its id as `agent_id`,
or the URL of any OpenAI-style Responses endpoint, and set `ASSISTANT_TOKEN` to its token.

📖 [Getting started][wiki-getting-started] goes on from here to members and mail.

---

## 📚 Where next

- [The wiki][wiki]: [Installing][wiki-installing] for a server your client starts,
  [Clients][wiki-clients] for Claude Code, [Codex][], [Antigravity][], [Cursor][], [VS Code][] and
  n8n, [Deployment][wiki-deployment], and [Configuration][wiki-configuration].
- [How Hotline works][wiki-architecture] explains agents, members, tasks and tenants, and the
  [Specification][wiki-specification] holds every rule.
- Hotline is built on [kubed-mcp][quick-mcp], the [FastMCP][] platform it shares with two sibling
  servers: [selenium-flow][], a browser on your [Selenium Grid][] for agents, and [mcp-kb][], which
  serves [Agent Skills][] and prompts from git and [WebDAV][].
- [CONTRIBUTING.md][contributing]: set up the repo, run the tests, ship a release.
- [Issues][issues]: questions, bugs and ideas.

---

## 🔗 References

- [Model Context Protocol][MCP]: how agents call tools and read resources.
- [A2A][]: the Agent2Agent protocol, with its Agent Cards and tasks.
- [JSON-RPC][]: the wire format of A2A's endpoints.
- [n8n][]: workflow automation with AI Agents, the backend Hotline was built for.
- [Responses API][]: OpenAI's API for agent turns, which Hotline's backend speaks.
- [Claude Code][], [Codex][], [Antigravity][], [Cursor][] and [VS Code][]: MCP clients with a setup
  in the wiki.
- [FastMCP][]: the Python MCP framework underneath kubed-mcp.
- [Redis][]: the shared store for several replicas.
- [OpenAPI][]: the format of the HTTP contract.
- [uvx][]: runs a Python package without installing it.
- [MCP Registry][]: the public list of MCP servers.
- [Selenium Grid][], [Agent Skills][] and [WebDAV][]: what the sibling servers work with.

---

## 📜 Licence

MIT. See [LICENSE][license].

[A2A]: https://a2a-protocol.org/
[Agent Skills]: https://agentskills.io/
[Antigravity]: https://antigravity.google/
[Claude Code]: https://code.claude.com/docs/en/overview
[Codex]: https://openai.com/codex/
[contributing]: https://github.com/kubed-io/hotline/blob/main/CONTRIBUTING.md
[Cursor]: https://cursor.com/
[docker-hub-image]: https://hub.docker.com/r/kubed/hotline
[FastMCP]: https://gofastmcp.com/
[issues]: https://github.com/kubed-io/hotline/issues
[JSON-RPC]: https://www.jsonrpc.org/
[license]: https://github.com/kubed-io/hotline/blob/main/LICENSE
[MCP]: https://modelcontextprotocol.io/
[MCP Registry]: https://registry.modelcontextprotocol.io/
[mcp-kb]: https://github.com/kubed-io/mcp-kb
[n8n]: https://n8n.io/
[OpenAPI]: https://www.openapis.org/
[pypi-project]: https://pypi.org/project/kubed-hotline/
[quick-mcp]: https://github.com/kubed-io/quick-mcp
[Redis]: https://redis.io/
[registry-entry]: https://registry.modelcontextprotocol.io/v0.1/servers/io.kubed%2Fhotline/versions/latest
[releases]: https://github.com/kubed-io/hotline/releases
[Responses API]: https://platform.openai.com/docs/api-reference/responses
[selenium-flow]: https://github.com/kubed-io/selenium-flow
[Selenium Grid]: https://www.selenium.dev/documentation/grid/
[uvx]: https://docs.astral.sh/uv/guides/tools/
[VS Code]: https://code.visualstudio.com/
[WebDAV]: https://datatracker.ietf.org/doc/html/rfc4918
[wiki]: https://github.com/kubed-io/hotline/wiki
[wiki-architecture]: https://github.com/kubed-io/hotline/wiki/Architecture
[wiki-clients]: https://github.com/kubed-io/hotline/wiki/Clients
[wiki-configuration]: https://github.com/kubed-io/hotline/wiki/Configuration
[wiki-deployment]: https://github.com/kubed-io/hotline/wiki/Deployment
[wiki-endpoints]: https://github.com/kubed-io/hotline/wiki/Endpoints
[wiki-fronting-agents]: https://github.com/kubed-io/hotline/wiki/Fronting-Agents
[wiki-fronting-agents-approvals]: https://github.com/kubed-io/hotline/wiki/Fronting-Agents#approvals
[wiki-getting-started]: https://github.com/kubed-io/hotline/wiki/Getting-Started
[wiki-installing]: https://github.com/kubed-io/hotline/wiki/Installing
[wiki-members]: https://github.com/kubed-io/hotline/wiki/Members-and-Mail
[wiki-resources]: https://github.com/kubed-io/hotline/wiki/Resources
[wiki-specification]: https://github.com/kubed-io/hotline/wiki/Specification
[wiki-tenants]: https://github.com/kubed-io/hotline/wiki/Tenants-and-Selections
[wiki-tools]: https://github.com/kubed-io/hotline/wiki/Tools
