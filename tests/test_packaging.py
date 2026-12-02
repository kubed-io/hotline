"""Packaging, Dockerfile, and workflow consistency checks."""

from __future__ import annotations

import pathlib
import re
import sys
import tomllib

import pytest
import yaml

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
