"""The operator commands (owner role): create, suspend, activate. All-or-nothing, with events,
and the command line around them. Passwords are never printed or logged."""

from __future__ import annotations

import io

import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from app import cli
from app.auth.errors import Conflict, NotFound, WeakPassword
from app.auth.factory import build_auth_service
from app.tenants import operator
from app.tenants.validation import ValidationFailure
from tests.auth_support import auth_env  # noqa: F401  (pytest fixture)
from tests.db.test_auth_safety import logs  # noqa: F401  (pytest fixture)

pytestmark = pytest.mark.db

PASSWORD = "Correct-Horse-Battery-9"


def owner_service(env):
    """The auth service on the OWNER role, exactly what the command line builds."""
    return build_auth_service(env.service.settings, env.database.owner_engine)


def create(env, slug="acme-traders", **overrides):
    values = {
        "slug": slug, "name": "Acme Traders", "owner_email": f"boss@{slug}.example",
        "owner_name": "Boss", "password": PASSWORD, **overrides,
    }  # fmt: skip
    return operator.create_tenant(owner_service(env), **values)


def count(env, slug):
    rows = env.owner_sql(
        "SELECT (SELECT count(*) FROM tenants WHERE slug = :s),"
        " (SELECT count(*) FROM tenant_profile p JOIN tenants t ON t.id = p.tenant_id"
        "   WHERE t.slug = :s),"
        " (SELECT count(*) FROM tenant_settings x JOIN tenants t ON t.id = x.tenant_id"
        "   WHERE t.slug = :s),"
        " (SELECT count(*) FROM users u JOIN tenants t ON t.id = u.tenant_id WHERE t.slug = :s)",
        s=slug,
    )
    return tuple(rows[0])


def login(env, slug, email, password=PASSWORD):
    body = {"workspace": slug, "email": email, "password": password, "client_type": "native"}
    return env.request("POST", "/auth/login", json=body)


def test_create_tenant_makes_everything_in_one_go(auth_env):
    create(auth_env)
    assert count(auth_env, "acme-traders") == (1, 1, 1, 1)
    response = login(auth_env, "acme-traders", "boss@acme-traders.example")
    assert response.status_code == 200, response.text
    token = response.json()["access_token"]
    company = auth_env.request("GET", "/company", token).json()["company"]
    assert company["legal_name"] == "Acme Traders" and company["display_name"] == "Acme Traders"
    settings = auth_env.request("GET", "/settings", token).json()["settings"]
    assert settings["timezone"] == "Asia/Kolkata"
    assert settings["contact_days"] == [1, 2, 3, 4, 5, 6]
    assert auth_env.request("GET", "/tenant", token).json()["tenant"]["status"] == "active"
    actions = auth_env.owner_sql(
        "SELECT action FROM audit_log a JOIN tenants t ON t.id = a.tenant_id "
        "WHERE t.slug = 'acme-traders' ORDER BY a.created_at"
    )
    assert {row[0] for row in actions} >= {"tenant.created", "user.owner_created"}


def test_a_workspace_created_by_the_auth_cli_path_also_has_a_profile_and_settings(auth_env):
    ws = auth_env.workspace()
    assert count(auth_env, ws.slug) == (1, 1, 1, 1)


def test_a_duplicate_slug_or_email_is_refused_and_leaves_nothing_behind(auth_env):
    create(auth_env)
    with pytest.raises(Conflict):
        create(auth_env, name="Another Name")
    assert count(auth_env, "acme-traders") == (1, 1, 1, 1)


@pytest.mark.parametrize(
    "slug",
    ["ab", "x" * 41, "Acme", "acme_traders", "-acme", "acme-", "acme traders", "admin", "api",
     "www", "app", "", "acme/../x", "acmé"],
)  # fmt: skip
def test_bad_or_reserved_slugs_are_refused(auth_env, slug):
    with pytest.raises(ValidationFailure):
        create(auth_env, slug=slug)
    assert auth_env.owner_sql("SELECT count(*) FROM tenants WHERE slug = :s", s=slug)[0][0] == 0


def test_a_weak_password_or_bad_email_creates_nothing(auth_env):
    with pytest.raises(WeakPassword):
        create(auth_env, password="short")
    with pytest.raises(ValidationFailure):
        create(auth_env, owner_email="not-an-email")
    assert count(auth_env, "acme-traders") == (0, 0, 0, 0)


def test_a_failure_part_way_leaves_nothing_behind(auth_env, monkeypatch):
    def explode(*args, **kwargs):
        raise RuntimeError("simulated failure after the rows were written")

    monkeypatch.setattr(operator, "record_event", explode)
    with pytest.raises(RuntimeError):
        create(auth_env)
    assert count(auth_env, "acme-traders") == (0, 0, 0, 0)  # the transaction was rolled back


def test_suspend_and_activate_change_access_and_leave_events(auth_env):
    create(auth_env)
    service = owner_service(auth_env)
    token = login(auth_env, "acme-traders", "boss@acme-traders.example").json()["access_token"]
    assert operator.set_status(service, slug="acme-traders", status="suspended") is True
    assert operator.set_status(service, slug="acme-traders", status="suspended") is False
    assert auth_env.request("GET", "/company", token).status_code == 401
    assert login(auth_env, "acme-traders", "boss@acme-traders.example").status_code == 401
    assert operator.set_status(service, slug="acme-traders", status="active") is True
    assert auth_env.request("GET", "/company", token).status_code == 200
    rows = auth_env.owner_sql(
        "SELECT action, before, after FROM audit_log a JOIN tenants t ON t.id = a.tenant_id "
        "WHERE t.slug = 'acme-traders' AND action IN ('tenant.suspended', 'tenant.activated') "
        "ORDER BY a.created_at"
    )
    assert [(r[0], r[1]["status"], r[2]["status"]) for r in rows] == [
        ("tenant.suspended", "active", "suspended"), ("tenant.activated", "suspended", "active"),
    ]  # fmt: skip


def test_an_unknown_workspace_cannot_be_suspended(auth_env):
    with pytest.raises(NotFound):
        operator.set_status(owner_service(auth_env), slug="no-such-tenant", status="suspended")


def test_the_application_role_cannot_suspend_another_tenant(auth_env):
    """Suspending is an operator power: the API's own role may not change tenant status."""
    ws = auth_env.workspace()
    other = auth_env.workspace()
    try:
        with auth_env.database.app_engine.begin() as connection:
            connection.execute(
                text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(ws.tenant_id)}
            )
            connection.execute(
                text("UPDATE tenants SET status = 'suspended' WHERE id = :o"),
                {"o": other.tenant_id},
            )
    except ProgrammingError:
        pass  # no UPDATE privilege on the column at all: just as good
    status = auth_env.owner_sql("SELECT status FROM tenants WHERE id = :o", o=other.tenant_id)
    assert status[0][0] == "active"


# ----- the command line -------------------------------------------------------------------


@pytest.fixture
def operator_cli(auth_env, monkeypatch):
    monkeypatch.setattr(cli, "_owner_service", lambda: owner_service(auth_env))
    return auth_env


def run_cli(monkeypatch, *argv, password: str | None = None):
    if password is not None:
        monkeypatch.setattr("sys.stdin", io.StringIO(password + "\n"))
    return cli.main(list(argv))


def test_cli_creates_suspends_and_activates(operator_cli, monkeypatch, capsys, logs):
    code = run_cli(
        monkeypatch, "create-tenant", "--slug", "beta-stores", "--name", "Beta Stores",
        "--owner-email", "boss@beta.example", "--password-stdin", password=PASSWORD,
    )  # fmt: skip
    out = capsys.readouterr()
    assert code == 0 and "beta-stores" in out.out
    assert PASSWORD not in out.out + out.err
    assert PASSWORD not in "\n".join(logs.lines)
    assert run_cli(monkeypatch, "suspend-tenant", "--slug", "beta-stores") == 0
    assert "suspended" in capsys.readouterr().out
    assert run_cli(monkeypatch, "suspend-tenant", "--slug", "beta-stores") == 0
    assert "already" in capsys.readouterr().out
    assert run_cli(monkeypatch, "activate-tenant", "--slug", "beta-stores") == 0
    assert "active" in capsys.readouterr().out


def test_cli_reports_errors_without_a_traceback(operator_cli, monkeypatch, capsys):
    assert run_cli(monkeypatch, "suspend-tenant", "--slug", "nobody") == 1
    assert "not found" in capsys.readouterr().err.lower()
    code = run_cli(
        monkeypatch, "create-tenant", "--slug", "admin", "--name", "X",
        "--owner-email", "a@b.example", "--password-stdin", password=PASSWORD,
    )  # fmt: skip
    err = capsys.readouterr().err
    assert code == 1 and "slug" in err and "reserved" in err
    assert PASSWORD not in err


def test_cli_has_no_way_to_pass_a_password_on_the_command_line():
    with pytest.raises(SystemExit):
        cli.main(["create-tenant", "--slug", "gamma", "--name", "G", "--owner-email",
                  "a@b.example", "--password", "Secret-Passw0rd!"])  # fmt: skip
