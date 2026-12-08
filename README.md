# Hotline

**One switchboard for every agent you run.** Talk A2A and MCP on the front, plug in any agentic backend on the back — interactive coding sessions, cluster workers, workflow agents, webhooks, and remote A2A peers — and reach every one of them through the same clean interface. 📞

[![🧪 Test](https://github.com/kubed-io/hotline/actions/workflows/test.yml/badge.svg)](https://github.com/kubed-io/hotline/actions/workflows/test.yml)
[![🧹 Lint](https://github.com/kubed-io/hotline/actions/workflows/lint.yml/badge.svg)](https://github.com/kubed-io/hotline/actions/workflows/lint.yml)
[![🛡️ Quality](https://github.com/kubed-io/hotline/actions/workflows/quality.yml/badge.svg)](https://github.com/kubed-io/hotline/actions/workflows/quality.yml)
[![🗿 Package](https://github.com/kubed-io/hotline/actions/workflows/package.yml/badge.svg)](https://github.com/kubed-io/hotline/actions/workflows/package.yml)
[![📸 Image](https://github.com/kubed-io/hotline/actions/workflows/image.yml/badge.svg)](https://github.com/kubed-io/hotline/actions/workflows/image.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-%E2%89%A53.11-3776ab?logo=python&logoColor=white)](pyproject.toml)

---

## The whole idea, in one breath

Modern agent setups fragment fast: interactive coding sessions live in your editor, headless runners live in CI or Kubernetes, workflow agents live in n8n or APIs, and none of them speak the same protocol.

**Hotline sits in the middle.** It serves **MCP** and **A2A** to callers, consumes a wide variety of agentic backends behind a single config, and normalizes every one of them into an A2A-style task and messaging model.

```
Interactive & remote callers                 Backends (normalized to A2A)
──────────────────────────────               ────────────────────────────────────
IDE coding agents (MCP)    ──┐               ┌── Interactive peer sessions
Web AI clients (MCP HTTP)  ──┼──▶ Hotline ───┼── Queue-backed cluster workers
A2A 1.0 clients (HTTP/SSE) ──┘   (MCP + A2A) ├── GitHub Actions / CI dispatch
                                             ├── OpenAI Responses / workflow APIs
                                             └── Remote A2A agents & webhooks
```

---

## ✨ What Hotline brings together

| Capability | What it gives you |
|---|---|
| 🔌 **Dual-protocol front door** | Serves **MCP** (Streamable HTTP & stdio via `kubed-mcp`) alongside **A2A** task endpoints — one deployment, every client |
| 🧩 **Pluggable agentic backends** | Bridges interactive sessions, Redis/KEDA worker queues, GitHub `repository_dispatch`, OpenAI Responses APIs, webhooks, and native A2A peers behind one uniform model |
| 🪪 **Human-friendly addressing** | Key state by immutable session or task IDs while letting people and agents address peers by readable names |
| 📬 **Async tasks & live handoffs** | Long-running work returns a handle immediately, tracks status, and delivers the answer back to the caller without hanging tool calls |
| 🔭 **Built for production clusters** | Ships as a non-root container image (`kubed/hotline`), exposes `/started`, `/health` and `/ready` probes, and supports optional OpenTelemetry + Pyroscope telemetry via `kubed-mcp[telemetry]` |

---

## 🚧 Project status

**Epic 1 is built.** Hotline serves MCP and A2A 1.0 in front of the agents in its config, reaches them through its first backend, `openai_responses`, and keeps every task and conversation on one store: in memory, or on Redis for several replicas. Members' directory and identity are built too (`hotline member`); mail and more backends come next.

The architecture and roadmap live in the [Architecture](https://github.com/kubed-io/hotline/wiki/Architecture) wiki page — new capabilities land incrementally as issues and PRs.

### What it serves

- **MCP** at `/mcp`, or on stdio: the tools `list_agents`, `send_message` and `get_task` (and `check_inbox`, to a member's connection), and the `task://` and `card://` resources. A client picks a tool mode with `Hotline-Tools`: `directory` (the default), `agents` (a tool per agent) or `off`.
- **A2A 1.0:** one Agent Card and one JSON-RPC endpoint per agent, at `/agents/{name}/.well-known/agent-card.json` and `/agents/{name}/a2a` for an agent in the `default` namespace, and `/agents/{namespace}/{name}/…` for one in any other. `/.well-known/agent-card.json` and `/a2a` serve the default agent: `a2a.default_agent`, or the sole agent when it's unset. With several agents and no `default_agent`, they answer 404.
- **HTTP:** `GET /agents` (the roster as JSON), `/health`, and the OpenAPI document at `/openapi.yaml`.
- **Members:** a session or a runner job joins the pool as `<namespace>/<name>` with `hotline member join`, and appears in `list_agents` and `GET /agents` (filter with `label=KEY=VALUE`) and as an Agent Card. `join` takes `--name`, `--namespace`, `--label KEY=VALUE`, `--harness` and `--env-file`; `heartbeat` and `leave` keep and end it; `take` and `ack` read its mail, and `send` answers it (there is no reply: an answer is a message). It reaches Hotline at `HOTLINE_URL` (`HOTLINE_TOKEN` as the gateway's bearer), or a Redis store directly (which needs the server's own config: `CONFIG_FILE`, or the same environment). Details are in the [wiki](https://github.com/kubed-io/hotline/wiki).

```bash
HOTLINE_URL=https://hotline.example.com hotline member join --name reviewer --label team=docs
```

---

## 🚀 Run it

### A config

The agents come from a config file. [`examples/config.yaml`](examples/config.yaml) is one that loads, with every section explained. Every setting also has an env var and a flag, all listed by `hotline --help`; a flag beats an env var, which beats the file.

The example reads its credentials from `ASSISTANT_TOKEN`, `OPENAI_API_KEY` and `RESEARCHER_KEY`, and doesn't load without them. Export them first: every command below reads them, the Docker one through `-e`. `hotline check` loads a config and exits, non-zero when it doesn't load:

```sh
export ASSISTANT_TOKEN=your-n8n-token OPENAI_API_KEY=sk-... RESEARCHER_KEY=your-key
hotline check --config-file examples/config.yaml
```

The example's `a2a.public_url` is `https://hotline.example.com`, the URL every Agent Card advertises. Run locally, override it with `A2A_PUBLIC_URL` or `--a2a-public-url`, as below, or an A2A client follows the card there.

Run it with Docker, the config mounted. The image runs as UID 65534, so the mounted file must be readable by that user: `chmod 644 examples/config.yaml`, or mount its directory read-only with permissions that let that user enter it (`chmod 755`) and read the file.

```sh
docker run --rm -p 127.0.0.1:8000:8000 \
  -v "$PWD/examples/config.yaml:/etc/hotline/config.yaml:ro" \
  -e CONFIG_FILE=/etc/hotline/config.yaml \
  -e A2A_PUBLIC_URL=http://127.0.0.1:8000 \
  -e ASSISTANT_TOKEN -e OPENAI_API_KEY -e RESEARCHER_KEY \
  kubed/hotline:latest
```

The port is published on `127.0.0.1` only. To expose Hotline, put it behind a proxy and behind auth, as the [deployment notes](#deployment-notes) say.

Or install from source. A plain `hotline` serves stdio; the example config serves http:

```sh
git clone --recurse-submodules git@github.com:kubed-io/hotline.git
cd hotline
pip install -e .
hotline --config-file examples/config.yaml --host 127.0.0.1 \
  --a2a-public-url http://127.0.0.1:8000
```

Check the readiness probe:

```sh
curl -s http://127.0.0.1:8000/ready
```

`/health` reports the server's name, version and components: each agent's status, the A2A front door, and the store:

```sh
curl -s http://127.0.0.1:8000/health
```

Point any MCP client at `http://127.0.0.1:8000/mcp`, and any A2A client at an agent's card, such as `http://127.0.0.1:8000/agents/assistant/.well-known/agent-card.json`.

### One replica

The memory engine is the default: no setting, and nothing else to run. Tasks and conversations live in the process and end with it.

### Several replicas

Set `STORE_ENGINE=redis` and `REDIS_HOST` (and `REDIS_PORT`, `REDIS_PASSWORD` as needed) on every replica. They share one store under one prefix (`STORE_PREFIX`, `hotline` by default), so a task started on one replica is read, woken and cancelled from any other. An unreachable Redis fails the boot.

More than one replica on the memory engine is a misconfiguration: each replica keeps its own tasks, and a caller's next request finds none of them. `/health`'s `store` report shows the engine. With no `store` section it reads `{"engine": "memory", "prefix": "hotline"}`; behind a load balancer its `engine` must be `redis`.

Each running MCP-task turn holds one Redis pubsub connection, and the connection pools grow under load and keep their connections (measured: about 2.6 Redis clients per concurrent MCP-task turn). Size Redis's client limit for that.

In Kubernetes, beside a Service named `redis`, set `enableServiceLinks: false`, or the `REDIS_PORT` Kubernetes injects stops the boot.

### Deployment notes

- **Behind a proxy or a cache, set `a2a.public_url`** (`A2A_PUBLIC_URL`) to the URL callers reach Hotline at. Unset, an Agent Card's URLs follow the request's `Host` header.
- **Callers are self-declared, not authenticated.** A caller names itself with `Hotline-Agent`, or with an `?agent=` query parameter when it sends no header, and Hotline believes it. Deploy behind auth, with the gateway setting `Hotline-Agent` on every request from a verified identity (a header it sets beats the query), or stripping `agent` from the query. A caller that names none is `anonymous` on MCP and `a2a` on A2A, and anonymous callers share their tasks.
- **Set `server.graceful_timeout` short** (`GRACEFUL_TIMEOUT`, 15 seconds by default). Open A2A SSE streams end only when it runs out, so they hold every stop that long ([#42](https://github.com/kubed-io/hotline/issues/42)).
- **Set the pod's termination grace period with running turns in mind.** A stopping replica fails its running turns at once (`the server stopped; send again`), and the other replicas read that. Its drain then waits for those turns' backend calls to end, so the process stays up until the backend answers, bounded only by the grace period.
- **Put credentials in `auth` and `params` through `{env: NAME}`**, never in the file: Hotline reads the variable at load, as `examples/config.yaml` does.

---

## 📚 Where to look next

| Looking for… | Go here |
|---|---|
| Full manual & generated tool reference | [Hotline Wiki](https://github.com/kubed-io/hotline/wiki) · [Tools](https://github.com/kubed-io/hotline/wiki/Tools) · [Configuration](https://github.com/kubed-io/hotline/wiki/Configuration) · [Endpoints](https://github.com/kubed-io/hotline/wiki/Endpoints) |
| System design, backends & protocol mapping | [Architecture](https://github.com/kubed-io/hotline/wiki/Architecture) |
| Local setup, tests, CI gates & changelog rules | [CONTRIBUTING.md](CONTRIBUTING.md) |
| Architectural invariants & agent notes | [AGENTS.md](AGENTS.md) |
| Release history | [CHANGELOG.md](CHANGELOG.md) |

---

## 📜 Licence

MIT. See [LICENSE](LICENSE).
