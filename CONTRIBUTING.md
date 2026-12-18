# Contributing

## Run the tests

You need Python 3.11 or newer and git:

```sh
git clone --recurse-submodules https://github.com/kubed-io/hotline.git
cd hotline
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[test]"
ruff check .
pytest
```

The tests that run on a store run on the memory engine. To run them on [Redis][] too, start one
and name it, for example with [Docker][]:

```sh
docker run -d --name hotline-test-redis -p 6379:6379 redis:8
HOTLINE_TEST_REDIS_HOST=127.0.0.1 pytest
```

Each test writes under a prefix of its own and deletes only its own keys afterwards. The port is
`HOTLINE_TEST_REDIS_PORT`, 6379 by default.

## The rules the code keeps

[AGENTS.md][agents] has the project's invariants and its layout table. Read it before a change
that touches the server.

- Python 3.11 is the floor. A pull request is tested on 3.11 and 3.15, and a merge to `main` and
  every release on 3.11 through 3.15, so avoid constructs newer than 3.11.
- [Ruff][] checks the whole checkout, tests included. The rules are `[tool.ruff.lint]` in
  [`pyproject.toml`][pyproject], and lines are at most 88 columns.
- `kubed/` is a [PEP 420][pep-420] namespace package with no `__init__.py`, so `kubed.hotline`
  installs beside `kubed.mcp`, `kubed.mcp_kb` and `kubed.selenium_flow`.
  [`tests/test_packaging.py`][test-packaging] fails if one appears.
- A behaviour change updates its page of the [spec][spec] in the same pull request.

## The wiki

The [wiki][wiki] is a git submodule at `wiki/`. An older clone gets it with
`git submodule update --init`. Nothing in the build needs it, and without it the wiki tests skip.

Four pages are generated from the running server: Tools, Resources, Configuration and Endpoints.
[`scripts/generate_wiki.py`][generate-wiki], a wrapper over `kubed.mcp.docs` from
[kubed-mcp][quick-mcp], writes them or checks them:

```sh
python scripts/generate_wiki.py            # write the pages
python scripts/generate_wiki.py --check    # fail if one is out of date
```

Never edit a generated page by hand. Prose for one goes in `wiki/notes/<Page>.notes.md`, which the
generator adds to the page's end. The `.notes.md` suffix matters: a GitHub wiki addresses a page by
its file name whatever its folder, and [`tests/test_wiki.py`][test-wiki] fails on a note that would
shadow a page. The same test fails when a generated page is stale.

To change a wiki page, commit inside `wiki/` on a branch, then commit the new submodule pointer in
the repo. [`wiki.yml`][wiki-yml] publishes the wiki from `main` after a merge.

## What a pull request runs

A pull request out of draft runs these checks, collected by [`pr.yml`][pr-yml]:

| Check | What it does |
|---|---|
| `PR Tasks` | Assigns the author, and checks that `CHANGELOG.md` has a new line under `[Unreleased]`, unless the pull request has the `no changelog` label |
| `Test / Test results` | `pytest` on Python 3.11 and 3.15 with a Redis beside it, and `Lint OpenAPI` ([Redocly][] over `generated/openapi.yaml`). It fails when any of them fails, and it is the check `main` requires |
| `Lint / Ruff`, `Lint / Dependency Audit`, `Lint / Dockerfile Lint` | `ruff check .`, [pip-audit][] over the runtime dependencies, and [hadolint][] over the `Dockerfile` |
| `Package / Package` | Builds the sdist and wheel, runs `twine check --strict`, installs the wheel clean and runs `hotline --help` |
| `Checks` | Collects failures into `checks-report` and, on a pull request labelled `agent`, starts the review agent |
| `CodeQL`, `Workflow Audit` | [CodeQL][] over Python and Actions, and [zizmor][] over the workflows ([`quality.yml`][quality-yml]) |

The multi-arch image ([`image.yml`][image-yml]) builds on merges to `main` and on releases.

When a check needs an exception, put the rule and the reason in [`.github/zizmor.yml`][zizmor-yml]
or [`.hadolint.yaml`][hadolint-yaml], never a bare ignore.

## The changelog

[`CHANGELOG.md`][changelog] is the release notes: at a release, [`publish.yml`][publish-yml] stamps
a version heading on `[Unreleased]` and publishes it to the GitHub Release.

- One short line per entry, written for a user: what they can now do.
- Only `Added`, `Changed`, `Fixed` and `Removed`, in that order.
- Internal work (CI, refactors, tests, docs) takes the `no changelog` label and adds no line.
- Edit only `[Unreleased]`. Published sections never change, and versions come from git tags
  through [setuptools-scm][].

## Before you push

`ruff check .`, `pytest` and `python scripts/generate_wiki.py --check` all pass.

[agents]: https://github.com/kubed-io/hotline/blob/main/AGENTS.md
[changelog]: https://github.com/kubed-io/hotline/blob/main/CHANGELOG.md
[CodeQL]: https://codeql.github.com/
[Docker]: https://docs.docker.com/get-started/
[generate-wiki]: https://github.com/kubed-io/hotline/blob/main/scripts/generate_wiki.py
[hadolint]: https://github.com/hadolint/hadolint
[hadolint-yaml]: https://github.com/kubed-io/hotline/blob/main/.hadolint.yaml
[image-yml]: https://github.com/kubed-io/hotline/blob/main/.github/workflows/image.yml
[pep-420]: https://peps.python.org/pep-0420/
[pip-audit]: https://github.com/pypa/pip-audit
[pr-yml]: https://github.com/kubed-io/hotline/blob/main/.github/workflows/pr.yml
[publish-yml]: https://github.com/kubed-io/hotline/blob/main/.github/workflows/publish.yml
[pyproject]: https://github.com/kubed-io/hotline/blob/main/pyproject.toml
[quality-yml]: https://github.com/kubed-io/hotline/blob/main/.github/workflows/quality.yml
[quick-mcp]: https://github.com/kubed-io/quick-mcp
[Redis]: https://redis.io/
[Redocly]: https://redocly.com/docs/cli/
[Ruff]: https://docs.astral.sh/ruff/
[setuptools-scm]: https://setuptools-scm.readthedocs.io/
[spec]: https://github.com/kubed-io/hotline/wiki/Specification
[test-packaging]: https://github.com/kubed-io/hotline/blob/main/tests/test_packaging.py
[test-wiki]: https://github.com/kubed-io/hotline/blob/main/tests/test_wiki.py
[wiki]: https://github.com/kubed-io/hotline/wiki
[wiki-yml]: https://github.com/kubed-io/hotline/blob/main/.github/workflows/wiki.yml
[zizmor]: https://docs.zizmor.sh/
[zizmor-yml]: https://github.com/kubed-io/hotline/blob/main/.github/zizmor.yml
