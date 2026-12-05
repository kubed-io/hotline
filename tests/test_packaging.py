"""Packaging, Dockerfile, and workflow consistency checks."""

from __future__ import annotations

import pathlib
import re
import sys
import tomllib

import pytest
import yaml
from packaging.requirements import Requirement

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


def test_every_subpackage_is_declared() -> None:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    declared = set(data["tool"]["setuptools"]["packages"])
    discovered = {
        ".".join(p.parent.relative_to(REPO).parts)
        for p in (REPO / "kubed").rglob("__init__.py")
    }
    assert declared == discovered, (
        f"pyproject.toml [tool.setuptools].packages ({sorted(declared)}) "
        f"must match actual packages ({sorted(discovered)})"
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
    assert "kubed-mcp[tasks,store]>=0.10.0,<0.11" in deps


def test_the_telemetry_extra_pins_kubed_mcp_as_the_dependency_does() -> None:
    project = _project()
    base = _named(project["dependencies"], "kubed-mcp")
    extra = _named(project["optional-dependencies"]["telemetry"], "kubed-mcp")
    assert "telemetry" in extra.extras
    assert extra.specifier == base.specifier


def test_direct_imports_are_declared() -> None:
    names = {Requirement(d).name for d in _project()["dependencies"]}
    assert {"kubed-mcp", "httpx2", "pydantic", "anyio", "starlette"} <= names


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


def test_the_plugin_ships_as_package_data_not_a_package() -> None:
    """The hotline skill (MCP-21) is read from the installed package's ``plugin/``."""
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    assert "plugin/**/*" in data["tool"]["setuptools"]["package-data"]["kubed.hotline"]
    plugin = REPO / "kubed" / "hotline" / "plugin"
    assert (plugin / "skills" / "hotline" / "SKILL.md").is_file()
    assert not list(plugin.rglob("*.py")), "plugin/ is data: no Python, no package"
