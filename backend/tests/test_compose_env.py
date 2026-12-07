"""Compose files, .env.example and the deploy docs must agree with each other (no database needed).

These guard the first-deploy failure "APP_DATABASE_URL is required": every variable that compose
insists on must be documented in .env.example AND, if it needs a real value on a server, in
infra/README.md. They also prove the owner database URL exists only in the migrate service.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE = REPO_ROOT / "docker-compose.yml"
OVERRIDE = REPO_ROOT / "docker-compose.override.yml"
DEPLOY = REPO_ROOT / "infra" / "docker-compose.deploy.yml"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
INFRA_README = REPO_ROOT / "infra" / "README.md"
ENTRYPOINT = REPO_ROOT / "backend" / "scripts" / "entrypoint.sh"

REQUIRED_VAR = re.compile(r"\$\{([A-Z][A-Z0-9_]*):\?")


@pytest.fixture(scope="module", autouse=True)
def repo_files_visible():
    # Inside the dev container only ./backend is mounted; CI runs these on the full checkout.
    if not COMPOSE.exists():
        pytest.skip("compose files are not visible from here (runs in CI)")


def example_values() -> dict[str, str]:
    values = {}
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def required_in(path: Path) -> set[str]:
    return set(REQUIRED_VAR.findall(path.read_text(encoding="utf-8")))


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


# --- item 2: every required variable is documented -------------------------------------------


@pytest.mark.parametrize("path", [COMPOSE, DEPLOY], ids=lambda p: p.name)
def test_every_required_compose_variable_is_in_env_example(path):
    missing = sorted(required_in(path) - set(example_values()))
    assert not missing, f"{path.name} requires {missing}, but .env.example does not list them"


def test_required_variables_with_placeholder_values_are_explained_in_the_deploy_guide():
    """A variable that holds a 'local-dev-only' placeholder locally needs a real value on a
    server, so infra/README.md must name it (this is what was missing for APP_DATABASE_URL)."""
    values = example_values()
    guide = INFRA_README.read_text(encoding="utf-8")
    needs_real_value = sorted(
        name
        for name in required_in(COMPOSE) | required_in(DEPLOY)
        if "local-dev-only" in values.get(name, "")
    )
    assert "APP_DATABASE_URL" in needs_real_value  # the test is looking at the right thing
    undocumented = [name for name in needs_real_value if name not in guide]
    assert not undocumented, f"infra/README.md does not mention: {undocumented}"


def test_deploy_guide_tells_operators_to_add_the_new_url_to_existing_servers():
    guide = INFRA_README.read_text(encoding="utf-8")
    assert "APP_DATABASE_URL" in guide
    assert "existing server" in guide


def test_env_example_comment_above_each_database_url_describes_that_variable():
    """The OWNER comment once sat above APP_DATABASE_URL: check the block above each one."""
    lines = ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()

    def comment_above(name: str) -> str:
        index = next(i for i, line in enumerate(lines) if line.startswith(f"{name}="))
        block = []
        for line in reversed(lines[:index]):
            if not line.startswith("#"):
                break
            block.append(line)
        return "\n".join(reversed(block))

    owner, runtime = comment_above("DATABASE_URL"), comment_above("APP_DATABASE_URL")
    assert "OWNER" in owner
    assert "RUNTIME" not in owner
    assert "RUNTIME" in runtime
    assert "OWNER" not in runtime.replace("not the owner", "")


# --- item 5: only the migrate service has the owner URL --------------------------------------


def services() -> dict:
    return load(COMPOSE)["services"]


def env_of(service: dict) -> dict:
    env = service.get("environment", {})
    return env if isinstance(env, dict) else dict(item.split("=", 1) for item in env)


@pytest.mark.parametrize("name", ["api", "worker"])
def test_api_and_worker_do_not_get_the_owner_database_url(name):
    env = env_of(services()[name])
    assert "DATABASE_URL" not in env, f"{name} must not receive the owner credentials"
    assert "APP_DATABASE_URL" in env


@pytest.mark.parametrize("path", [COMPOSE, OVERRIDE, DEPLOY], ids=lambda p: p.name)
def test_no_service_other_than_migrate_ever_mentions_the_owner_url(path):
    if not path.exists():
        pytest.skip("not present")
    for name, service in load(path).get("services", {}).items():
        if name != "migrate":
            assert "DATABASE_URL" not in env_of(service), name


def test_migrate_service_runs_alembic_with_the_owner_url():
    migrate = services()["migrate"]
    assert migrate["command"] == ["alembic", "upgrade", "head"]
    assert migrate["restart"] == "no"
    assert {"DATABASE_URL", "APP_DATABASE_URL"} <= set(env_of(migrate))


@pytest.mark.parametrize("name", ["api", "worker"])
def test_api_and_worker_wait_for_migrate_to_finish_successfully(name):
    depends = services()[name]["depends_on"]
    assert depends["migrate"]["condition"] == "service_completed_successfully"


def test_nothing_runs_migrations_at_container_start():
    assert "alembic" not in ENTRYPOINT.read_text(encoding="utf-8")
    for path in (COMPOSE, OVERRIDE, DEPLOY):
        if path.exists():
            assert "RUN_MIGRATIONS" not in path.read_text(encoding="utf-8")
