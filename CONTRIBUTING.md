# Contributing

## Getting set up

```bash
git clone --recurse-submodules git@github.com:kubed-io/hotline.git
cd hotline
pip install -e ".[test]"
ruff check .
pytest
```

`ruff check .` covers the whole checkout, tests included — the rule set lives in
`[tool.ruff.lint]` in `pyproject.toml`. The line limit is 88 columns.

**Python 3.11 is the floor**, and a pull request is tested on 3.11 and 3.14 — both ends of
the range. A merge to `main` and every release sweep 3.11 through 3.14. Avoid 3.12+
constructs so the oldest leg stays green.

`kubed/` is a **PEP 420 namespace package** and has no `__init__.py`. That is what lets
`kubed.hotline` install alongside `kubed.mcp`, `kubed.mcp_kb`, and `kubed.selenium_flow`;
`tests/test_packaging.py` fails if one appears.

The submodule is the GitHub wiki, checked out at `wiki/`. An existing clone picks it up
with `git submodule update --init`. Nothing in the build requires it, so a clone without
it still works (wiki tests skip).

## Where things live

| Path | Holds |
|---|---|
| `kubed/hotline/` | `app.py` builds the `QuickMCP` server and routes; `main.py` is the CLI entry point |
| `scripts/` | `requirements.py` feeds the Dockerfile from `pyproject.toml`; `generate_wiki.py` builds generated wiki pages |
| `tests/` | Unit tests (`test_hello.py`), packaging/workflow guards (`test_packaging.py`), and wiki checks (`test_wiki.py`) |
| `wiki/` | The GitHub wiki submodule — architecture, guides, and generated reference pages |
| `wiki/notes/` | Hand-written prose (`<Page>.notes.md`) folded into generated wiki pages |

## The wiki is generated

`scripts/generate_wiki.py` renders reference pages in-process from the live server
(`Tools.md` from `create_app()`), so the wiki never drifts from what actually ships:

```bash
python scripts/generate_wiki.py            # write the pages
python scripts/generate_wiki.py --check    # fail if they are out of date
```

`.github/workflows/wiki.yml` regenerates and pushes on every change to `kubed/`, `wiki`,
or the generator on `main`. Pull requests check staleness inside `tests/test_wiki.py`.

Prose that belongs on a *generated* page goes in `wiki/notes/<Page>.notes.md`. The
`.notes.md` suffix is required because GitHub addresses wiki pages by basename regardless
of folder; `tests/test_wiki.py` fails on any shadowing.

## What CI checks

A pull request runs these gates (`pr.yml` collects PR Tasks, Test, Lint, and Package in
one run; drafts run none of them):

| Check | What it is |
|---|---|
| `PR Tasks` | Auto-assigns the author and checks that `CHANGELOG.md` has a new `[Unreleased]` entry (escape hatch: `no changelog` label) |
| `Test / Test (3.11)` / `Test / Test (3.14)` | `pytest` at both ends of the supported Python range |
| `Test / Test results` | One check standing for every Test leg: it fails when any leg did, and it is the one to require |
| `Lint / Ruff` / `Lint / Dependency Audit` / `Lint / Dockerfile Lint` | `ruff check .` over the whole checkout, `pip-audit` over runtime dependencies, and `hadolint` over `Dockerfile` |
| `Package / Package` | Builds sdist + wheel, runs `twine check --strict`, and verifies clean wheel install + `hotline --help` |
| `Checks` | Collects failures into `checks-report` and, on `agent` PRs, dispatches the review agent |
| `CodeQL` / `Workflow Audit` | `quality.yml` — CodeQL (Python + Actions) and `zizmor` |

The multi-arch container image (`image.yml`) builds on merges to `main` and releases rather
than on every PR.

When a quality gate needs a deliberate exception, record the rule and its reason in
`.github/zizmor.yml` or `.hadolint.yaml` — never a bare ignore.

## The changelog

`CHANGELOG.md` **is the release notes**: `publish.yml` hands `[Unreleased]` to
`duplocloud/version-bump`, which stamps a version heading on it and publishes it to the
GitHub Release.

- **One short line per entry**, written for a user — what they can now do.
- **Only `Added` / `Changed` / `Fixed` / `Removed`**, in that order.
- **Internal work** (CI, refactors, tests, docs) takes the **`no changelog`** label and
  adds no line.
- **Only ever edit `[Unreleased]`** — published sections are immutable, and versions come
  from git tags via `setuptools_scm`.

## Before you push

Read `AGENTS.md` for project invariants, and make sure `ruff check .`, `pytest`, and
`python scripts/generate_wiki.py --check` all pass.
