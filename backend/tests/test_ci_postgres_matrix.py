"""CI must test the oldest PostgreSQL the docs promise AND the version docker compose runs."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CI = REPO_ROOT / ".github" / "workflows" / "ci.yml"
COMPOSE = REPO_ROOT / "docker-compose.yml"
DOCS = REPO_ROOT / "docs" / "database.md"


@pytest.fixture(scope="module", autouse=True)
def repo_files_visible():
    if not CI.exists():
        pytest.skip("repository files are not visible from here (runs in CI)")


def matrix_versions() -> list[int]:
    job = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["backend-postgres"]
    return sorted(int(v) for v in job["strategy"]["matrix"]["postgres"])


def documented_minimum() -> int:
    match = re.search(r"PostgreSQL (\d+)\+", DOCS.read_text(encoding="utf-8"))
    assert match, "docs/database.md must state the supported minimum as 'PostgreSQL N+'"
    return int(match.group(1))


def compose_version() -> int:
    match = re.search(r"image:\s*postgres:(\d+)", COMPOSE.read_text(encoding="utf-8"))
    assert match
    return int(match.group(1))


def test_matrix_includes_the_documented_minimum_and_the_compose_version():
    versions = matrix_versions()
    assert documented_minimum() in versions, "the oldest supported version is not tested"
    assert compose_version() in versions, "the version we actually run is not tested"
    assert max(versions) >= compose_version()


def test_the_service_container_uses_the_matrix_version():
    job = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["backend-postgres"]
    assert "matrix.postgres" in job["services"]["postgres"]["image"]
    assert job["strategy"]["fail-fast"] is False  # one old version failing must not hide the rest


def test_required_check_named_backend_still_exists_and_depends_on_every_matrix_leg():
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    gate = jobs["backend"]
    assert gate["name"] == "backend"  # branch protection requires this exact name
    assert "backend-postgres" in gate["needs"]
    assert gate["if"].strip().startswith("always()")  # runs (and fails) even if a leg failed
