# AGENTS.md

Lightweight guide for coding agents working in `kubed-io/hotline`. Keep this file short,
concrete, and current — add a bullet under **Learned invariants** whenever a PR establishes
a rule that is easy to break by accident.

## What this repo is

`hotline` (`kubed-hotline`, package `kubed.hotline`, CLI `hotline`, image `kubed/hotline`)
is an A2A + MCP hub built on `kubed-mcp` (`kubed-io/quick-mcp`). It serves MCP and A2A on
the front and normalizes heterogeneous agentic backends into an A2A-style model.

The spec lives in the wiki submodule (`wiki/superpowers/specs/`); `wiki/Architecture.md`
is the overview.

## Layout

| Path | Owns |
|---|---|
| `kubed/hotline/main.py` | The whole composition: `components()`, `build`, the `cli` console script |
| `kubed/hotline/components.py` | Every `kubed.mcp.Component`: its config section, what it registers, its health |
| `kubed/hotline/config.py` | The config sections (`hub`, `a2a`, `serving`, and the root's `agents`) |
| `kubed/hotline/domain/` | Pure models: cards, task states, content, records, commands, refusals |
| `kubed/hotline/backends/` | The `Backend` interface, entry-point discovery, the registry, `openai_responses` |
| `kubed/hotline/hub/` | `Hub` (the one service every front door calls), directory, records, turns |
| `kubed/hotline/mcp/` | The MCP front door: tools, resources, visibility, instructions |
| `kubed/hotline/a2a/` | The A2A front door: wire models, the method table, routes |
| `kubed/hotline/http/` | The plain HTTP front door: `/agents` |
| `kubed/hotline/caller.py`, `views.py` | The request's caller; the JSON every front door returns |
| `kubed/hotline/upstream/` | Stand-ins for unreleased `kubed-mcp` features; each names the issue that deletes it |
| `scripts/requirements.py` | Exports runtime/build requirements from `pyproject.toml` for Docker |
| `scripts/generate_wiki.py` | Renders generated wiki pages (`wiki/Tools.md`) from the live server |
| `tests/` | Unit tests, packaging/workflow guards, and wiki staleness checks |
| `wiki/` | GitHub wiki submodule (`kubed-io/hotline.wiki.git`); the spec is `wiki/superpowers/specs/` |

## Non-negotiable rules

1. **PEP 420 namespace:** `kubed/` must NEVER have an `__init__.py`. Every subpackage under
   `kubed/hotline` must be explicitly listed in `[tool.setuptools].packages` in
   `pyproject.toml`. `tests/test_packaging.py` enforces both.
2. **FastMCP through `kubed.mcp`:** Import FastMCP/MCP symbols through `kubed.mcp` rather
   than pinning `fastmcp` directly. `kubed-mcp` owns the FastMCP pin.
3. **Python 3.11 floor:** PRs test on 3.11 and 3.14; `main` and releases sweep 3.11–3.14.
   Avoid 3.12+ syntax.
4. **Wiki stays in sync:** Whenever tools or documented surfaces change, run
   `python scripts/generate_wiki.py`. Hand-written prose for generated pages goes in
   `wiki/notes/<Page>.notes.md` (never `wiki/notes/<Page>.md`, which shadows the page).
5. **Changelog discipline:** Only edit `[Unreleased]` in `CHANGELOG.md` (short, user-facing
   lines). Never edit released sections or bump versions by hand. Internal-only PRs use the
   `no changelog` label.
6. **Public repository hygiene:** Never commit homelab hostnames, personal emails, internal
   cluster domains, or credentials. Use `example.com` in examples and docs.

## Local verification

```bash
pip install -e ".[test,build]"
ruff check .
pytest
python scripts/generate_wiki.py --check
```

## Learned invariants

- **A blank names its work.** Unbuilt code raises `NotImplementedError("<spec rows>:
  kubed-io/hotline#<issue>")`. `grep -rn NotImplementedError kubed/` is what is left; fill a
  blank, and replace its skeleton test with the behaviour's own.
- **Components are the only wiring.** A new part is a `Component` in `components.py`, listed
  in `main.components()`. Its `__init__` does nothing, `register` gives the container recipes
  by type and builds nothing, and what it registers is imported inside `register`, so
  `hotline schema` loads no FastMCP (a test holds this).
- **Nothing is passed down by hand.** A class takes what it needs as annotated `__init__`
  parameters and the container builds it. A tool takes `Inject[T]`. A test swaps a part with
  `mcp.override(T, fake)`.
- **Front doors hold no rules.** MCP tools, A2A methods and HTTP routes translate their wire
  to a `domain` command, call `Hub`, and translate the answer. A refusal is a
  `domain.HotlineError` subclass, mapped per front door.
- **A backend is an entry point.** It subclasses `backends.Backend`, and its distribution
  names it in `[project.entry-points."backends.hotline.kubed.io"]`. Entry points exist only
  once the package is installed: use `pip install -e .`, never a bare `PYTHONPATH`.
- **`upstream/` only shrinks.** It mirrors a `kubed-mcp` call shape and adds no feature. When
  the release ships, delete the stand-in and import from `kubed.mcp`.
- **The image sets `ENV TRANSPORT=http`.** A plain `hotline` serves stdio (kubed-mcp 0.10's
  default); the container serves http.
- Never serve `/started`, `/health` or `/ready` yourself: kubed-mcp's health built-in owns them, and a duplicate route fails the boot.
