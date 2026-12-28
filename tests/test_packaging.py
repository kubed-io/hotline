"""Packaging, Dockerfile, and workflow consistency checks."""

from __future__ import annotations

import pathlib
import re
import subprocess
import sys
import tomllib
import zipfile
from importlib import metadata

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parent.parent
PYPROJECT = REPO / "pyproject.toml"
IMAGE_WORKFLOW = REPO / ".github" / "workflows" / "image.yml"
TEST_WORKFLOW = REPO / ".github" / "workflows" / "test.yml"
DOCKERFILE = REPO / "Dockerfile"

sys.path.insert(0, str(REPO / "scripts"))
import requirements  # noqa: E402


def _dockerfile_copied_paths() -> set[str]:
    found: set[str] = set()
    for raw in DOCKERFILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line.startswith("COPY ") or "--from=" in line:
            continue
        source = line.split()[1]
        if source != ".":
            found.add(source)
    return found


def _covered(path: str, patterns: set[str]) -> bool:
    for pattern in patterns:
        if pattern == path:
            return True
        if pattern.endswith("/**") and (
            path == pattern[:-3] or path.startswith(pattern[:-2])
        ):
            return True
    return False


def test_kubed_is_pep420_namespace() -> None:
    assert not (REPO / "kubed" / "__init__.py").exists(), (
        "kubed/ must remain a PEP 420 namespace package with no __init__.py"
    )


def _plugin_data_packages() -> set[str]:
    """The packages that the directories under ``plugin/`` holding a file install as.
    The manifest's folder is none: ``plugin`` ships it."""
    plugin = REPO / "plugin"
    return {
        ".".join(("kubed", "hotline", *d.relative_to(REPO).parts))
        for d in [plugin, *plugin.rglob("*")]
        if d.is_dir()
        and not d.name.startswith(".")
        and any(f.is_file() for f in d.iterdir())
    }


def test_every_subpackage_is_declared() -> None:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    declared = set(data["tool"]["setuptools"]["packages"])
    discovered = {
        ".".join(p.parent.relative_to(REPO).parts)
        for p in (REPO / "kubed").rglob("__init__.py")
    }
    data_dirs = _plugin_data_packages()
    assert declared == discovered | data_dirs | {"kubed.hotline.plugin"}, (
        f"pyproject.toml [tool.setuptools].packages ({sorted(declared)}) "
        f"must match actual packages ({sorted(discovered)}) "
        f"plus the skill's data directories ({sorted(data_dirs)})"
    )


def test_dockerfile_copies_are_watched_by_image_workflow() -> None:
    spec = yaml.safe_load(IMAGE_WORKFLOW.read_text(encoding="utf-8"))
    triggers = spec.get("on", spec.get(True))
    path_sets = [
        set(t["paths"])
        for t in triggers.values()
        if isinstance(t, dict) and "paths" in t
    ]
    assert path_sets, "image.yml push trigger should declare paths"
    for copied in _dockerfile_copied_paths():
        for patterns in path_sets:
            assert _covered(copied, patterns), (
                f"Dockerfile COPYs {copied!r} but image.yml paths {sorted(patterns)} does not watch it"
            )


def test_classifiers_match_test_matrix() -> None:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    classifiers = {
        m.group(1)
        for c in data["project"]["classifiers"]
        if (m := re.fullmatch(r"Programming Language :: Python :: (3\.\d+)", c))
    }
    matrix_expr = yaml.safe_load(TEST_WORKFLOW.read_text(encoding="utf-8"))["jobs"][
        "test"
    ]["strategy"]["matrix"]["python-version"]
    matrix_versions = set(re.findall(r'"(3\.\d+)"', str(matrix_expr)))
    assert classifiers == matrix_versions, (
        f"pyproject.toml Python classifiers ({sorted(classifiers)}) "
        f"must match test.yml matrix ({sorted(matrix_versions)})"
    )


def test_requirements_script_includes_telemetry_extra() -> None:
    data = requirements.read(PYPROJECT)
    runtime_deps = requirements.runtime(data, ["telemetry"])
    assert any(dep.startswith("kubed-mcp[telemetry]") for dep in runtime_deps)


def _project() -> dict:
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]


def _named(deps: list[str], name: str) -> Requirement:
    return next(r for r in map(Requirement, deps) if r.name == name)


def test_the_base_dependency_carries_the_store_and_tasks_extras() -> None:
    base = _named(_project()["dependencies"], "kubed-mcp")
    assert {"tasks", "store"} <= base.extras


def test_requirements_script_keeps_the_base_extras() -> None:
    deps = requirements.runtime(requirements.read(PYPROJECT), [])
    assert "kubed-mcp[tasks,store]>=0.18.2,<0.19" in deps


def test_the_telemetry_extra_pins_kubed_mcp_as_the_dependency_does() -> None:
    project = _project()
    base = _named(project["dependencies"], "kubed-mcp")
    extra = _named(project["optional-dependencies"]["telemetry"], "kubed-mcp")
    assert "telemetry" in extra.extras
    assert extra.specifier == base.specifier
    assert extra.url == base.url


def test_kubed_mcp_comes_from_the_index() -> None:
    """PyPI refuses a distribution whose metadata names a direct reference."""
    project = _project()
    for deps in (
        project["dependencies"],
        project["optional-dependencies"]["telemetry"],
    ):
        kubed = _named(deps, "kubed-mcp")
        assert kubed.url is None
        assert kubed.specifier == SpecifierSet(">=0.18.2,<0.19")


def test_direct_imports_are_declared() -> None:
    names = {Requirement(d).name for d in _project()["dependencies"]}
    assert {"kubed-mcp", "httpx2", "pydantic", "anyio", "starlette"} <= names


def test_the_installed_entry_points_are_the_ones_pyproject_names() -> None:
    """PKG-11, PKG-12: the backends and the notifier are registered in their groups,
    and the editable install is current (``pip install -e .`` after a change)."""
    declared = _project()["entry-points"]
    assert declared["notifiers.hotline.kubed.io"] == {
        "webhook": "kubed.hotline.notifiers.webhook:WebhookNotifier"
    }
    installed = metadata.distribution("kubed-hotline").entry_points
    for group, points in declared.items():
        assert {p.name: p.value for p in installed if p.group == group} == points, (
            f"{group}: run pip install -e ."
        )


def test_the_image_serves_http_on_every_address() -> None:
    """A plain hotline serves stdio (kubed-mcp 0.10); the container serves http."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    for setting in ("TRANSPORT=http", "HOST=0.0.0.0", "PORT=8000"):
        assert re.search(rf"\b{re.escape(setting)}\b", text), setting


def test_ci_runs_the_record_tests_on_redis() -> None:
    """A dropped Redis leg goes red here instead of skipping quietly."""
    test = yaml.safe_load(TEST_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["test"]
    redis = test.get("services", {}).get("redis", {})
    assert str(redis.get("image", "")).startswith("redis:8"), "test.yml runs no redis:8"
    step = next(s for s in test["steps"] if s.get("name") == "Test")
    env = step.get("env", {})
    for name in ("HOTLINE_TEST_REDIS_HOST", "HOTLINE_TEST_REDIS_PORT"):
        assert name in env, f"test.yml's Test step does not set {name}"


def test_the_plugin_is_data_listed_with_its_package_data() -> None:
    """The hotline skill (MCP-21) is data with no Python, and each directory holding
    its files is listed in ``packages`` with ``["*"]``."""
    setuptools = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["tool"][
        "setuptools"
    ]
    plugin = REPO / "plugin"
    assert (plugin / "skills" / "hotline" / "SKILL.md").is_file()
    assert not list(plugin.rglob("*.py")), "plugin/ is data: no Python, no package"
    data_dirs = _plugin_data_packages()
    assert data_dirs, "plugin/ holds no data directory"
    for name in data_dirs:
        assert name in setuptools["packages"], f"{name} is not in packages"
        assert setuptools["package-data"].get(name) == ["*"], f"{name} lacks ['*']"


def test_the_wheel_ships_the_skill_without_a_warning(tmp_path: pathlib.Path) -> None:
    """The bundled plugin, the hotline skill (MCP-21) and the check-mail prompt (MCP-42),
    reaches the wheel, and setuptools has nothing to say about it."""
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "-v",
            "--wheel-dir",
            str(tmp_path),
            str(REPO),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    output = done.stdout + done.stderr
    assert done.returncode == 0, output[-3000:]
    assert "is absent from the `packages` configuration" not in output, output[-3000:]
    (wheel,) = tmp_path.glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
    assert "kubed/hotline/plugin/skills/hotline/SKILL.md" in names
    assert "kubed/hotline/plugin/skills/listen/SKILL.md" in names
    assert "kubed/hotline/plugin/skills/listen/scripts/listen.js" in names
    assert "kubed/hotline/plugin/commands/check-mail.md" in names
    assert "kubed/hotline/plugin/.claude-plugin/plugin.json" in names


def test_the_stand_in_package_is_gone() -> None:
    """No Python source is left; a git-ignored ``__pycache__`` may be."""
    assert not list((REPO / "kubed" / "hotline" / "upstream").rglob("*.py"))


def test_ci_lints_the_openapi_document() -> None:
    """HTTP-3: a dropped lint step, a gate that ignores it, or a trigger that
    skips a change to the document or its rules goes red here."""
    spec = yaml.safe_load(TEST_WORKFLOW.read_text(encoding="utf-8"))
    jobs = spec["jobs"]
    lint = "@redocly/cli@2 lint --config redocly.yaml generated/openapi.yaml"
    runs = [step.get("run", "") for step in jobs["openapi"]["steps"]]
    assert any(lint in run for run in runs), "no openapi step runs the lint"
    assert "openapi" in jobs["results"]["needs"], "Test results does not need openapi"
    triggers = spec.get("on", spec.get(True))
    paths = set(triggers["push"]["paths"])
    for watched in ("redocly.yaml", "generated/**"):
        assert watched in paths, f"the push trigger does not watch {watched}"
