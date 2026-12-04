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
| 📬 **Async tasks & live handoffs** | Long-running work returns a handle immediately, tracks status, and delivers replies back to the caller without hanging tool calls |
| 🔭 **Built for production clusters** | Ships as a non-root container image (`kubed/hotline`), exposes `/started`, `/health` and `/ready` probes, and supports optional OpenTelemetry + Pyroscope telemetry via `kubed-mcp[telemetry]` |

---

## 🚧 Project status

Hotline is currently at its **bootstrap milestone**: a minimal `hello-world` MCP server with health probes wired into the full CI, packaging, container build, wiki generation, release, and `agent-flow` pipeline.

The architecture and roadmap live in the [Architecture](https://github.com/kubed-io/hotline/wiki/Architecture) wiki page — new capabilities land incrementally as issues and PRs.

---

## 🚀 Try the bootstrap server

Run it with Docker:

```sh
docker run --rm -p 8000:8000 kubed/hotline:latest
```

Hotline reads every kubed-mcp setting from the environment (all of them are in `hotline --help`), `REDIS_*` included. In Kubernetes, beside a Service named `redis`, set `enableServiceLinks: false`, or the `REDIS_PORT` Kubernetes injects stops the boot.

Or install from source. A plain `hotline` serves stdio, and `hotline --help` lists every flag and env var:

```sh
git clone --recurse-submodules git@github.com:kubed-io/hotline.git
cd hotline
pip install -e .
hotline --transport http --host 127.0.0.1 --port 8000
```

Check the readiness probe:

```sh
curl -s http://127.0.0.1:8000/ready
```

`/health` reports the server's name, version and components:

```sh
curl -s http://127.0.0.1:8000/health
```

Point any MCP client at `http://127.0.0.1:8000/mcp` and call `hello-world`.

---

## 📚 Where to look next

| Looking for… | Go here |
|---|---|
| Full manual & generated tool reference | [Hotline Wiki](https://github.com/kubed-io/hotline/wiki) · [Tools](https://github.com/kubed-io/hotline/wiki/Tools) |
| System design, backends & protocol mapping | [Architecture](https://github.com/kubed-io/hotline/wiki/Architecture) |
| Local setup, tests, CI gates & changelog rules | [CONTRIBUTING.md](CONTRIBUTING.md) |
| Architectural invariants & agent notes | [AGENTS.md](AGENTS.md) |
| Release history | [CHANGELOG.md](CHANGELOG.md) |

---

## 📜 Licence

MIT. See [LICENSE](LICENSE).
