# Copilot Instructions

Read `AGENTS.md` and `CONTRIBUTING.md` before reviewing or editing code in this repository.

## Key rules

- `kubed/` is a PEP 420 namespace package and must never contain `__init__.py`.
- Python 3.11 is the floor; avoid 3.12+ syntax.
- `kubed-mcp` owns the FastMCP pin; import FastMCP symbols through `kubed.mcp`.
- Never edit published sections of `CHANGELOG.md`; add user-visible entries only under `[Unreleased]`, or apply the `no changelog` label for internal-only changes.
- Run `ruff check .`, `pytest`, and `python scripts/generate_wiki.py --check` before pushing.
- Keep public documentation free of homelab hostnames, private credentials, or internal cluster details.
