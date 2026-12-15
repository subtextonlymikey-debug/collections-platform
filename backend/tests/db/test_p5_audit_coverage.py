"""Every route that changes something must leave an audit event (default: it is a test failure
when a new route has no entry here). The registry maps each non-GET route to the request that
exercises it and the audit action it must write. A route may only be exempt with a written
reason."""

from __future__ import annotations

import pytest
from fastapi.routing import APIRoute

from tests.auth_support import auth_env  # noqa: F401  (pytest fixture)
from tests.db.party_support import grant, make_party, merge
from tests.db.test_auth_api import NEW_PASSWORD, create_user, make_key
from tests.db.test_tenants_api import FULL, PNG, SETTINGS, etag, put, upload

pytestmark = pytest.mark.db

READ_ONLY = {"GET", "HEAD", "OPTIONS"}

# Routes that deliberately write no event, with the reason. Keep this list short.
EXEMPT = {
    ("POST", "/auth/refresh"): "rotating a refresh token is not a change; replaying an old one "
    "IS logged (auth.refresh_reuse_detected, tested in tests/db/test_auth_api.py)",
}


def _fresh_token(env, ws):
    return env.token(ws)


def case_login(env, ws, owner):
    return env.login(ws), "auth.login"


def case_logout(env, ws, owner):
    return env.request("POST", "/auth/logout", _fresh_token(env, ws)), "auth.logout"


def case_logout_all(env, ws, owner):
    return env.request("POST", "/auth/logout-all", _fresh_token(env, ws)), "auth.logout_all"


def case_change_password(env, ws, owner):
    body = {"current_password": ws.password, "new_password": NEW_PASSWORD}
    response = env.request("POST", "/auth/change-password", _fresh_token(env, ws), json=body)
    return response, "auth.password_changed"


def case_create_user(env, ws, owner):
    body = {"name": "Coverage", "email": "coverage@acme.invalid", "role": "viewer",
            "temporary_password": "Temporary-Pass-Word-1"}  # fmt: skip
    return env.request("POST", "/users", owner, json=body), "user.created"


def case_update_user(env, ws, owner):
    user_id, _, _ = create_user(env, owner, "staff")
    return env.request("PATCH", f"/users/{user_id}", owner, json={"role": "viewer"}), (
        "user.role_changed"
    )


def case_reset_password(env, ws, owner):
    user_id, _, _ = create_user(env, owner, "staff")
    body = {"temporary_password": "Temporary-Pass-Word-2"}
    return env.request("POST", f"/users/{user_id}/reset-password", owner, json=body), (
        "user.password_reset"
    )


def case_create_key(env, ws, owner):
    body = {"name": "coverage", "scopes": ["agent:heartbeat"]}
    return env.request("POST", "/api-keys", owner, json=body), "apikey.created"


def case_revoke_key(env, ws, owner):
    key_id = make_key(env, owner)["id"]
    return env.request("DELETE", f"/api-keys/{key_id}", owner), "apikey.revoked"


def case_company(env, ws, owner):
    return put(env, owner, "/company", FULL, etag(env, owner, "/company")), "company.updated"


def case_logo_set(env, ws, owner):
    version = etag(env, owner, "/company")
    return upload(env, owner, PNG, "image/png", version), "company.logo_set"


def case_logo_removed(env, ws, owner):
    upload(env, owner, PNG, "image/png", etag(env, owner, "/company"))
    return env.request("DELETE", "/company/logo", owner), "company.logo_removed"


def case_settings(env, ws, owner):
    return put(env, owner, "/settings", SETTINGS, etag(env, owner, "/settings")), (
        "settings.updated"
    )


def case_holiday_added(env, ws, owner):
    body = {"holiday_date": "2027-01-26", "name": "Republic Day"}
    return env.request("POST", "/holidays", owner, json=body), "holiday.added"


def case_holiday_removed(env, ws, owner):
    env.request("POST", "/holidays", owner, json={"holiday_date": "2027-01-26", "name": "RD"})
    return env.request("DELETE", "/holidays/2027-01-26", owner), "holiday.removed"


def case_party_create(env, ws, owner):
    return env.request("POST", "/parties", owner, json={"name": "Coverage Co"}), "party.created"


def case_party_update(env, ws, owner):
    pid = make_party(env, owner)["id"]
    response = env.request("PATCH", f"/parties/{pid}", owner, json={"notes": "x"},
                           headers={"If-Match": '"1"'})  # fmt: skip
    return response, "party.updated"


def case_party_delete(env, ws, owner):
    pid = make_party(env, owner)["id"]
    return env.request("DELETE", f"/parties/{pid}", owner), "party.deleted"


def case_party_restore(env, ws, owner):
    pid = make_party(env, owner)["id"]
    env.request("DELETE", f"/parties/{pid}", owner)
    return env.request("POST", f"/parties/{pid}/restore", owner), "party.restored"


def case_party_opt_in(env, ws, owner):
    pid = make_party(env, owner, phone="9876543210")["id"]
    return grant(env, owner, pid), "party.opt_in"


def case_party_opt_out(env, ws, owner):
    pid = make_party(env, owner, phone="9876543210")["id"]
    grant(env, owner, pid)
    return env.request("POST", f"/parties/{pid}/opt-out", owner), "party.opt_out"


def case_party_merge(env, ws, owner):
    survivor = make_party(env, owner, "Survivor")["id"]
    other = make_party(env, owner, "Other")["id"]
    return merge(env, owner, survivor, [other]), "party.merged"


CASES = {
    ("POST", "/parties"): case_party_create,
    ("PATCH", "/parties/{party_id}"): case_party_update,
    ("DELETE", "/parties/{party_id}"): case_party_delete,
    ("POST", "/parties/{party_id}/restore"): case_party_restore,
    ("POST", "/parties/{party_id}/opt-in"): case_party_opt_in,
    ("POST", "/parties/{party_id}/opt-out"): case_party_opt_out,
    ("POST", "/parties/merge"): case_party_merge,
    ("POST", "/auth/login"): case_login,
    ("POST", "/auth/logout"): case_logout,
    ("POST", "/auth/logout-all"): case_logout_all,
    ("POST", "/auth/change-password"): case_change_password,
    ("POST", "/users"): case_create_user,
    ("PATCH", "/users/{user_id}"): case_update_user,
    ("POST", "/users/{user_id}/reset-password"): case_reset_password,
    ("POST", "/api-keys"): case_create_key,
    ("DELETE", "/api-keys/{key_id}"): case_revoke_key,
    ("PUT", "/company"): case_company,
    ("PUT", "/company/logo"): case_logo_set,
    ("DELETE", "/company/logo"): case_logo_removed,
    ("PUT", "/settings"): case_settings,
    ("POST", "/holidays"): case_holiday_added,
    ("DELETE", "/holidays/{day}"): case_holiday_removed,
}


def changing_routes(app) -> set[tuple[str, str]]:
    return {
        (method, route.path)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in route.methods
        if method not in READ_ONLY
    }


def test_every_route_that_changes_something_is_covered_or_exempt(make_settings):
    from app.main import create_app

    routes = changing_routes(create_app(make_settings()))
    assert len(routes) >= 15  # the walk really sees the routers
    missing = routes - set(CASES) - set(EXEMPT)
    assert not missing, (
        f"these routes change data but have no audit coverage case (add one in {__file__}): "
        f"{sorted(missing)}"
    )
    stale = (set(CASES) | set(EXEMPT)) - routes
    assert not stale, f"cases for routes that no longer exist: {sorted(stale)}"


@pytest.mark.parametrize("route", sorted(CASES), ids=lambda r: f"{r[0]} {r[1]}")
def test_each_changing_route_writes_its_audit_event(auth_env, route):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    before = auth_env.owner_sql("SELECT count(*) FROM audit_log WHERE tenant_id = :t",
                                t=ws.tenant_id)[0][0]  # fmt: skip
    response, action = CASES[route](auth_env, ws, owner)
    assert response.status_code in (200, 201, 204), (route, response.status_code, response.text)
    rows = auth_env.owner_sql(
        "SELECT action, ip FROM audit_log WHERE tenant_id = :t AND action = :a",
        t=ws.tenant_id, a=action,
    )  # fmt: skip
    assert rows, f"{route} did not write {action}"
    after = auth_env.owner_sql("SELECT count(*) FROM audit_log WHERE tenant_id = :t",
                               t=ws.tenant_id)[0][0]  # fmt: skip
    assert after > before


def test_exemptions_have_a_written_reason():
    assert all(len(reason) > 30 for reason in EXEMPT.values())
