"""The permission table, role rules and the "every route is protected" guard (no database)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.routing import APIRoute

from app.auth.permissions import (
    PERMISSIONS,
    ROLE_PERMISSIONS,
    ROLES,
    can_assign_role,
    permission_table_markdown,
    permissions_for,
)
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]

# An independent restatement of the table in the brief (section 5.5). If someone edits
# ROLE_PERMISSIONS without updating this table (and the docs), a test fails.
EXPECTED = {
    "owner": set(PERMISSIONS),
    "accountant": {
        "parties:read", "parties:write", "parties:merge", "invoices:read", "invoices:write",
        "invoices:approve", "payments:read", "payments:record", "reminders:read",
        "reminders:configure", "inbox:read", "inbox:reply", "reports:read", "settings:read",
        "audit:read",
    },
    "staff": {
        "parties:read", "parties:write", "invoices:read", "invoices:write", "invoices:approve",
        "inbox:read", "inbox:reply",
    },
    "viewer": {"parties:read", "invoices:read", "payments:read", "reports:read"},
}  # fmt: skip


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("permission", PERMISSIONS)
def test_every_role_against_every_permission(role, permission):
    assert (permission in permissions_for(role)) == (permission in EXPECTED[role])


def test_all_permission_names_from_the_brief_exist():
    assert set(PERMISSIONS) == {
        "parties:read", "parties:write", "parties:merge", "invoices:read", "invoices:write",
        "invoices:approve", "payments:read", "payments:record", "reminders:read",
        "reminders:configure", "inbox:read", "inbox:reply", "reports:read", "settings:read",
        "settings:manage", "users:manage", "apikeys:manage", "audit:read",
    }  # fmt: skip


def test_unknown_role_gets_nothing():
    assert permissions_for("superuser") == frozenset()
    assert permissions_for("") == frozenset()


def test_only_owners_manage_users_and_keys():
    for role in ROLES:
        owner = role == "owner"
        assert ("users:manage" in ROLE_PERMISSIONS[role]) is owner
        assert ("apikeys:manage" in ROLE_PERMISSIONS[role]) is owner
        assert ("settings:manage" in ROLE_PERMISSIONS[role]) is owner


@pytest.mark.parametrize("actor", ["accountant", "staff", "viewer", "nobody"])
@pytest.mark.parametrize("target", ROLES)
def test_non_owners_can_never_assign_any_role(actor, target):
    assert can_assign_role(actor, target) is False


@pytest.mark.parametrize("target", ROLES)
def test_owner_can_assign_every_role_but_not_invent_roles(target):
    assert can_assign_role("owner", target) is True
    assert can_assign_role("owner", "root") is False


def test_docs_permission_table_matches_the_code():
    docs = (REPO_ROOT / "docs" / "auth.md").read_text(encoding="utf-8")
    assert permission_table_markdown() in docs, "docs/auth.md permission table is out of date"


# ----- every route is public on purpose, or protected --------------------------------------

PUBLIC_ROUTES = {
    ("GET", "/health"),
    ("GET", "/health/ready"),
    ("POST", "/auth/login"),
    ("POST", "/auth/refresh"),
    ("GET", "/debug/sentry-error"),  # local only
}


def _calls(dependant):
    for dependency in dependant.dependencies:
        yield dependency.call
        yield from _calls(dependency)


def test_every_non_public_route_has_an_authentication_check(make_settings):
    app = create_app(make_settings())  # ENVIRONMENT=local: includes the debug routes
    unprotected = []
    seen = 0
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in route.methods:
            seen += 1
            if (method, route.path) in PUBLIC_ROUTES:
                continue
            kinds = {getattr(call, "auth_kind", None) for call in _calls(route.dependant)}
            if not kinds & {"user", "api_key"}:
                unprotected.append((method, route.path))
    assert seen > 10
    assert unprotected == [], f"routes without an auth check: {unprotected}"


def test_public_routes_are_exactly_the_documented_ones(make_settings):
    app = create_app(make_settings())
    open_routes = set()
    for route in app.routes:
        if isinstance(route, APIRoute):
            for method in route.methods:
                kinds = {getattr(call, "auth_kind", None) for call in _calls(route.dependant)}
                if not kinds & {"user", "api_key"}:
                    open_routes.add((method, route.path))
    assert open_routes == PUBLIC_ROUTES
