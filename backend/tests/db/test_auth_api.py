"""Authentication end to end: real FastAPI app, real PostgreSQL, restricted application role."""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.db import tenant_session
from app.models import DataSource
from tests.auth_support import DEFAULT_PASSWORD, auth_env  # noqa: F401

pytestmark = pytest.mark.db

NEW_PASSWORD = "Another-Strong-Passphrase-9"
WRONG = "definitely-the-wrong-password"
INVALID = {
    "error": {"code": "invalid_credentials", "message": "Invalid workspace, email or password"}
}


def create_user(env, owner_token, role="staff", password="Temporary-Pass-Word-1", email=None):
    email = email or f"{role}-{uuid.uuid4().hex[:6]}@acme.invalid"
    response = env.request(
        "POST", "/users", owner_token,
        json={"name": role.title(), "email": email, "role": role, "temporary_password": password},
    )  # fmt: skip
    assert response.status_code == 201, response.text
    return response.json()["id"], email, password


def refresh_with(env, refresh_token):
    return env.request("POST", "/auth/refresh", json={"refresh_token": refresh_token})


def ready_token(env, ws, email, temporary):
    """Log in with a temporary password, change it, and return a fully usable access token."""
    first = login_as(env, ws, email, temporary).json()["access_token"]
    env.request("POST", "/auth/change-password", first, json={
        "current_password": temporary, "new_password": NEW_PASSWORD})  # fmt: skip
    return login_as(env, ws, email, NEW_PASSWORD).json()["access_token"]


def login_as(env, ws, email, password):
    return env.request(
        "POST", "/auth/login",
        json={"workspace": ws.slug, "email": email, "password": password, "client_type": "native"},
    )  # fmt: skip


# ----- login ---------------------------------------------------------------------------------


def test_login_success_and_me(auth_env):
    ws = auth_env.workspace()
    response = auth_env.login(ws)
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "Bearer" and body["expires_in"] == 900
    assert body["user"]["email"] == ws.email and body["user"]["role"] == "owner"
    assert "password_hash" not in response.text and "argon2" not in response.text
    assert response.headers["cache-control"] == "no-store"

    me = auth_env.request("GET", "/auth/me", body["access_token"])
    assert me.status_code == 200
    assert me.json()["role"] == "owner"
    assert me.json()["tenant"]["slug"] == ws.slug
    assert "users:manage" in me.json()["permissions"]
    assert me.headers["cache-control"] == "no-store"


def test_failures_are_identical_for_wrong_password_unknown_email_and_unknown_workspace(auth_env):
    ws = auth_env.workspace()
    attempts = [
        auth_env.login(ws, WRONG),
        auth_env.request("POST", "/auth/login", json={
            "workspace": ws.slug, "email": "nobody@acme.invalid", "password": WRONG}),
        auth_env.request("POST", "/auth/login", json={
            "workspace": "no-such-workspace", "email": ws.email, "password": ws.password}),
    ]  # fmt: skip
    for response in attempts:
        assert response.status_code == 401
        assert response.json() == INVALID
        assert response.headers["www-authenticate"] == "Bearer"
        assert response.headers["cache-control"] == "no-store"


def test_unknown_email_still_runs_a_password_check(auth_env, monkeypatch):
    calls = []
    original = auth_env.service.passwords.dummy_verify
    monkeypatch.setattr(
        auth_env.service.passwords, "dummy_verify", lambda p: calls.append(1) or original(p)
    )
    ws = auth_env.workspace()
    auth_env.request("POST", "/auth/login", json={
        "workspace": ws.slug, "email": "ghost@acme.invalid", "password": WRONG})  # fmt: skip
    assert calls == [1]


def test_login_is_case_insensitive_for_email(auth_env):
    ws = auth_env.workspace()
    assert login_as(auth_env, ws, ws.email.upper(), ws.password).status_code == 200


def test_lockout_after_five_failures_looks_like_a_wrong_password_and_expires(auth_env):
    ws = auth_env.workspace()
    for _ in range(5):
        assert auth_env.login(ws, WRONG).status_code == 401
    # Locked now: even the CORRECT password is refused, with the very same answer.
    locked = auth_env.login(ws)
    assert locked.status_code == 401 and locked.json() == INVALID
    assert auth_env.owner_sql("SELECT failed_login_count FROM users")[0][0] == 5
    assert auth_env.owner_sql("SELECT locked_until > now() FROM users")[0][0] is True

    # Time passes: the lock period ends.
    auth_env.owner_sql("UPDATE users SET locked_until = now() - interval '1 minute'")
    assert auth_env.login(ws).status_code == 200
    row = auth_env.owner_sql("SELECT failed_login_count, locked_until FROM users")[0]
    assert tuple(row) == (0, None)


def test_a_failure_after_the_lock_expired_starts_counting_again(auth_env):
    ws = auth_env.workspace()
    for _ in range(5):
        auth_env.login(ws, WRONG)
    auth_env.owner_sql("UPDATE users SET locked_until = now() - interval '1 minute'")
    auth_env.login(ws, WRONG)
    count, locked = auth_env.owner_sql("SELECT failed_login_count, locked_until FROM users")[0]
    assert count == 1 and locked is None


def test_success_resets_the_failure_counter(auth_env):
    ws = auth_env.workspace()
    for _ in range(3):
        auth_env.login(ws, WRONG)
    assert auth_env.owner_sql("SELECT failed_login_count FROM users")[0][0] == 3
    assert auth_env.login(ws).status_code == 200
    assert auth_env.owner_sql("SELECT failed_login_count FROM users")[0][0] == 0


def test_lockout_is_per_account_not_per_workspace(auth_env):
    ws = auth_env.workspace()
    token = auth_env.token(ws)
    _, email, password = create_user(auth_env, token, "staff")
    for _ in range(5):
        auth_env.request("POST", "/auth/login", json={
            "workspace": ws.slug, "email": email, "password": WRONG})  # fmt: skip
    assert login_as(auth_env, ws, email, password).status_code == 401  # staff locked
    assert auth_env.login(ws).status_code == 200  # owner unaffected


def test_login_failures_are_recorded_as_security_events(auth_env):
    ws = auth_env.workspace()
    auth_env.login(ws, WRONG)
    auth_env.login(ws)
    actions = [r[0] for r in auth_env.owner_sql("SELECT action FROM audit_log ORDER BY created_at")]
    assert "auth.login_failed" in actions and "auth.login" in actions


def test_old_password_hash_parameters_are_upgraded_on_login(auth_env):
    from app.auth.passwords import PasswordService

    ws = auth_env.workspace()
    outdated = PasswordService(2, 19456, 2).hash(ws.password)  # parallelism differs from the app
    auth_env.owner_sql("UPDATE users SET password_hash = :h", h=outdated)
    passwords = auth_env.service.passwords
    assert passwords.needs_rehash(outdated) is True
    assert auth_env.login(ws).status_code == 200
    upgraded = auth_env.owner_sql("SELECT password_hash FROM users")[0][0]
    assert upgraded != outdated and passwords.needs_rehash(upgraded) is False
    assert auth_env.login(ws).status_code == 200  # still the same password


def test_disabled_user_and_suspended_workspace_cannot_log_in(auth_env):
    ws = auth_env.workspace()
    token = auth_env.token(ws)
    user_id, email, password = create_user(auth_env, token, "staff")
    auth_env.request("PATCH", f"/users/{user_id}", token, json={"is_active": False})
    assert login_as(auth_env, ws, email, password).json() == INVALID
    auth_env.owner_sql("UPDATE tenants SET status = 'suspended'")
    assert auth_env.login(ws).json() == INVALID
    # ...and the owner's existing token stops working as well
    assert auth_env.request("GET", "/auth/me", token).status_code == 401


# ----- tokens on requests ---------------------------------------------------------------------


@pytest.mark.parametrize("header", [None, "Basic abc", "Bearer", "Bearer not.a.jwt", "bearer "])
def test_bad_or_missing_credentials_are_401_with_challenge(auth_env, header):
    headers = {"Authorization": header} if header else {}
    response = auth_env.request("GET", "/auth/me", headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert set(response.json()["error"]) == {"code", "message"}


def test_expired_access_token_is_rejected(auth_env):
    ws = auth_env.workspace()
    login = auth_env.login(ws).json()
    claims = auth_env.service.tokens.decode_access_token(login["access_token"])
    expired = auth_env.service.tokens.issue_access_token(
        user_id=claims.user_id, tenant_id=claims.tenant_id, role=claims.role,
        session_id=claims.session_id, token_version=claims.token_version,
        now=datetime.now(UTC) - timedelta(hours=1),
    )  # fmt: skip
    assert auth_env.request("GET", "/auth/me", expired).status_code == 401


def test_token_claiming_another_tenant_is_rejected_by_the_database(auth_env):
    a, b = auth_env.workspace(), auth_env.workspace()
    claims = auth_env.service.tokens.decode_access_token(auth_env.token(a))
    forged = auth_env.service.tokens.issue_access_token(  # validly SIGNED, wrong tenant
        user_id=claims.user_id, tenant_id=b.tenant_id, role=claims.role,
        session_id=claims.session_id, token_version=claims.token_version,
    )  # fmt: skip
    assert auth_env.request("GET", "/auth/me", forged).status_code == 401


# ----- refresh, logout ------------------------------------------------------------------------


def test_refresh_rotates_and_reuse_of_an_old_token_revokes_the_family(auth_env):
    ws = auth_env.workspace()
    first = auth_env.login(ws).json()
    second = refresh_with(auth_env, first["refresh_token"])
    assert second.status_code == 200
    second = second.json()
    assert second["refresh_token"] != first["refresh_token"]
    assert auth_env.request("GET", "/auth/me", second["access_token"]).status_code == 200

    # The first token is presented again: theft is assumed, the whole session dies.
    replay = refresh_with(auth_env, first["refresh_token"])
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "invalid_refresh_token"
    again = refresh_with(auth_env, second["refresh_token"])
    assert again.status_code == 401
    assert auth_env.request("GET", "/auth/me", second["access_token"]).status_code == 401
    actions = [r[0] for r in auth_env.owner_sql("SELECT action FROM audit_log")]
    assert "auth.refresh_reuse_detected" in actions


def test_refresh_token_is_stored_only_as_a_hash(auth_env):
    ws = auth_env.workspace()
    token = auth_env.login(ws).json()["refresh_token"]
    stored = auth_env.owner_sql("SELECT token_hash FROM refresh_tokens")
    assert len(stored) == 1 and stored[0][0] != token and token.split(".")[1] not in stored[0][0]


@pytest.mark.parametrize("bad", ["", "garbage", "a" * 32 + "." + "b" * 43, "x" * 400])
def test_unknown_or_malformed_refresh_tokens_are_rejected(auth_env, bad):
    response = auth_env.request("POST", "/auth/refresh", json={"refresh_token": bad})
    assert response.status_code == 401


def test_refresh_without_any_token_is_rejected(auth_env):
    assert auth_env.request("POST", "/auth/refresh").status_code == 401


def test_expired_refresh_token_is_rejected(auth_env):
    ws = auth_env.workspace()
    token = auth_env.login(ws).json()["refresh_token"]
    auth_env.owner_sql("UPDATE refresh_tokens SET expires_at = now() - interval '1 second'")
    assert refresh_with(auth_env, token).status_code == 401


def test_a_refresh_token_cannot_be_used_in_another_tenant(auth_env):
    a, b = auth_env.workspace(), auth_env.workspace()
    token = auth_env.login(a).json()["refresh_token"]
    swapped = b.tenant_id.hex + "." + token.split(".", 1)[1]
    assert refresh_with(auth_env, swapped).status_code == 401


def test_refresh_for_a_disabled_user_is_rejected(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    user_id, email, password = create_user(auth_env, owner, "staff")
    session = login_as(auth_env, ws, email, password).json()
    auth_env.request("PATCH", f"/users/{user_id}", owner, json={"is_active": False})
    bad = refresh_with(auth_env, session["refresh_token"])
    assert bad.status_code == 401


def test_web_clients_get_an_httponly_cookie_and_no_token_in_the_body(auth_env):
    ws = auth_env.workspace()
    response = auth_env.login(ws, client_type="web")
    assert "refresh_token" not in response.json()
    cookie = response.headers["set-cookie"].lower()
    assert "refresh_token=" in cookie and "httponly" in cookie
    assert "samesite=lax" in cookie and "path=/auth/refresh" in cookie
    assert "secure" not in cookie  # ENVIRONMENT=local; it is Secure in staging/production

    refreshed = auth_env.request("POST", "/auth/refresh")  # cookie is sent by the test client
    assert refreshed.status_code == 200 and "refresh_token" not in refreshed.json()
    assert auth_env.request("GET", "/auth/me", refreshed.json()["access_token"]).status_code == 200


def test_logout_ends_only_this_session(auth_env):
    ws = auth_env.workspace()
    one, two = auth_env.token(ws), auth_env.token(ws)
    assert auth_env.request("POST", "/auth/logout", one).status_code == 204
    assert auth_env.request("GET", "/auth/me", one).status_code == 401
    assert auth_env.request("GET", "/auth/me", two).status_code == 200


def test_logout_all_ends_every_session(auth_env):
    ws = auth_env.workspace()
    one, two = auth_env.token(ws), auth_env.token(ws)
    assert auth_env.request("POST", "/auth/logout-all", one).status_code == 204
    assert auth_env.request("GET", "/auth/me", one).status_code == 401
    assert auth_env.request("GET", "/auth/me", two).status_code == 401


def test_session_list_marks_the_current_session_and_hides_tokens(auth_env):
    ws = auth_env.workspace()
    one, two = auth_env.token(ws), auth_env.token(ws)
    response = auth_env.request("GET", "/auth/sessions", one)
    sessions = response.json()["sessions"]
    assert len(sessions) == 2 and sum(item["current"] for item in sessions) == 1
    assert {"id", "started_at", "last_used_at", "ip", "user_agent", "current"} == set(sessions[0])
    assert two not in response.text and one not in response.text


# ----- password change ------------------------------------------------------------------------


def test_change_password_revokes_other_sessions_and_old_tokens(auth_env):
    ws = auth_env.workspace()
    one, two = auth_env.token(ws), auth_env.token(ws)
    changed = auth_env.request("POST", "/auth/change-password", one, json={
        "current_password": ws.password, "new_password": NEW_PASSWORD})  # fmt: skip
    assert changed.status_code == 200
    assert auth_env.request("GET", "/auth/me", two).status_code == 401  # other session: gone
    assert auth_env.request("GET", "/auth/me", one).status_code == 401  # token_version moved on
    assert auth_env.request("GET", "/auth/me", changed.json()["access_token"]).status_code == 200
    assert auth_env.login(ws, ws.password).status_code == 401
    assert auth_env.login(ws, NEW_PASSWORD).status_code == 200


def test_change_password_rejects_wrong_current_weak_and_same_passwords(auth_env):
    ws = auth_env.workspace()
    token = auth_env.token(ws)
    path = "/auth/change-password"
    wrong = auth_env.request("POST", path, token, json={
        "current_password": WRONG, "new_password": NEW_PASSWORD})  # fmt: skip
    assert wrong.status_code == 400 and wrong.json()["error"]["code"] == "invalid_current_password"
    weak = auth_env.request("POST", path, token, json={
        "current_password": ws.password, "new_password": "short"})  # fmt: skip
    assert weak.status_code == 422 and weak.json()["error"]["code"] == "weak_password"
    common = auth_env.request("POST", path, token, json={
        "current_password": ws.password, "new_password": "password1234"})  # fmt: skip
    assert common.status_code == 422
    same = auth_env.request("POST", path, token, json={
        "current_password": ws.password, "new_password": ws.password})  # fmt: skip
    assert same.status_code == 422


def test_wrong_current_password_counts_towards_lockout(auth_env):
    ws = auth_env.workspace()
    token = auth_env.token(ws)
    for _ in range(5):
        auth_env.request("POST", "/auth/change-password", token, json={
            "current_password": WRONG, "new_password": NEW_PASSWORD})  # fmt: skip
    assert auth_env.login(ws).status_code == 401  # the account is locked


def test_temporary_password_must_be_changed_before_anything_else(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    _, email, temp = create_user(auth_env, owner, "accountant")
    session = login_as(auth_env, ws, email, temp).json()
    assert session["must_change_password"] is True
    token = session["access_token"]
    blocked = auth_env.request("GET", "/auth/me", token)
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "password_change_required"
    assert auth_env.request("GET", "/users", token).status_code == 403
    changed = auth_env.request("POST", "/auth/change-password", token, json={
        "current_password": temp, "new_password": NEW_PASSWORD})  # fmt: skip
    assert changed.status_code == 200
    assert auth_env.request("GET", "/auth/me", changed.json()["access_token"]).status_code == 200


def test_logout_is_allowed_while_a_password_change_is_pending(auth_env):
    ws = auth_env.workspace()
    _, email, temp = create_user(auth_env, auth_env.token(ws), "viewer")
    token = login_as(auth_env, ws, email, temp).json()["access_token"]
    assert auth_env.request("POST", "/auth/logout", token).status_code == 204


# ----- user management --------------------------------------------------------------------------


def test_owner_creates_lists_and_never_sees_hashes(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    create_user(auth_env, owner, "viewer")
    listing = auth_env.request("GET", "/users", owner)
    assert listing.status_code == 200 and len(listing.json()["users"]) == 2
    assert "argon2" not in listing.text and "password_hash" not in listing.text


def test_duplicate_email_in_the_same_workspace_conflicts(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    response = auth_env.request("POST", "/users", owner, json={
        "name": "Dup", "email": ws.email.upper(), "role": "staff",
        "temporary_password": "Temporary-Pass-Word-1"})  # fmt: skip
    assert response.status_code == 409 and response.json()["error"]["code"] == "email_taken"


def test_same_email_may_exist_in_two_workspaces(auth_env):
    a, b = auth_env.workspace(), auth_env.workspace()
    shared = "shared@acme.invalid"
    _, email, password = create_user(auth_env, auth_env.token(a), "staff", email=shared)
    create_user(auth_env, auth_env.token(b), "staff", email=shared)
    assert login_as(auth_env, a, email, password).status_code == 200
    assert login_as(auth_env, b, email, password).status_code == 200


def test_weak_temporary_password_is_rejected_without_echoing_it(auth_env):
    owner = auth_env.token(auth_env.workspace())
    response = auth_env.request("POST", "/users", owner, json={
        "name": "X", "email": "x@acme.invalid", "role": "staff",
        "temporary_password": "tiny-pw"})  # fmt: skip
    assert response.status_code == 422 and "tiny-pw" not in response.text


@pytest.mark.parametrize("role", ["accountant", "staff", "viewer"])
def test_only_owners_manage_users_and_keys(auth_env, role):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    _, email, password = create_user(auth_env, owner, role)
    token = ready_token(auth_env, ws, email, password)
    new_user = {"name": "n", "email": "n@acme.invalid", "role": "viewer",
                "temporary_password": "Temporary-Pass-Word-1"}  # fmt: skip
    for method, path, body in [
        ("GET", "/users", None),
        ("POST", "/users", new_user),
        ("GET", "/api-keys", None),
        ("POST", "/api-keys", {"name": "k", "scopes": ["api:read"]}),
    ]:
        response = auth_env.request(method, path, token, json=body)
        assert response.status_code == 403, (role, method, path)
        assert response.json()["error"]["code"] == "forbidden"
    assert auth_env.request("GET", "/auth/me", token).status_code == 200


def test_role_change_takes_effect_on_the_very_next_request(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    user_id, email, password = create_user(auth_env, owner, "staff")
    staff = ready_token(auth_env, ws, email, password)
    assert auth_env.request("GET", "/auth/me", staff).status_code == 200
    changed = auth_env.request("PATCH", f"/users/{user_id}", owner, json={"role": "viewer"})
    assert changed.status_code == 200 and changed.json()["role"] == "viewer"
    assert auth_env.request("GET", "/auth/me", staff).status_code == 401  # old role: rejected now
    fresh = login_as(auth_env, ws, email, NEW_PASSWORD).json()["access_token"]
    assert auth_env.request("GET", "/auth/me", fresh).json()["role"] == "viewer"


def test_disabling_a_user_takes_effect_immediately_and_kills_sessions(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    user_id, email, password = create_user(auth_env, owner, "accountant")
    ready_token(auth_env, ws, email, password)
    session = login_as(auth_env, ws, email, NEW_PASSWORD).json()
    assert auth_env.request("GET", "/auth/me", session["access_token"]).status_code == 200
    auth_env.request("PATCH", f"/users/{user_id}", owner, json={"is_active": False})
    assert auth_env.request("GET", "/auth/me", session["access_token"]).status_code == 401
    refresh = refresh_with(auth_env, session["refresh_token"])
    assert refresh.status_code == 401


def test_last_active_owner_can_never_be_demoted_or_disabled(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    for change in ({"role": "viewer"}, {"is_active": False}, {"role": "staff", "is_active": False}):
        response = auth_env.request("PATCH", f"/users/{ws.user_id}", owner, json=change)
        assert response.status_code == 409 and response.json()["error"]["code"] == "last_owner"
    assert auth_env.request("GET", "/auth/me", owner).status_code == 200


def test_a_second_owner_makes_demotion_possible_until_only_one_is_left(auth_env):
    ws = auth_env.workspace()
    first = auth_env.token(ws)
    second_id, email, temp = create_user(auth_env, first, "owner")
    second = ready_token(auth_env, ws, email, temp)
    demote = auth_env.request("PATCH", f"/users/{ws.user_id}", first, json={"role": "staff"})
    assert demote.status_code == 200
    # the second owner is now the last one and cannot remove themselves
    last = auth_env.request("PATCH", f"/users/{second_id}", second, json={"is_active": False})
    assert last.status_code == 409 and last.json()["error"]["code"] == "last_owner"
    owners = auth_env.owner_sql("SELECT count(*) FROM users WHERE role = 'owner' AND is_active")
    assert owners[0][0] == 1


def test_patch_without_changes_is_rejected(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    response = auth_env.request("PATCH", f"/users/{ws.user_id}", owner, json={})
    assert response.status_code == 400 and response.json()["error"]["code"] == "nothing_to_change"


def test_invalid_role_in_request_is_a_validation_error(auth_env):
    owner = auth_env.token(auth_env.workspace())
    response = auth_env.request("POST", "/users", owner, json={
        "name": "n", "email": "n@acme.invalid", "role": "god",
        "temporary_password": "Temporary-Pass-Word-1"})  # fmt: skip
    assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"


def test_reset_password_sets_a_temporary_one_and_revokes_sessions(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    user_id, email, password = create_user(auth_env, owner, "staff")
    session = login_as(auth_env, ws, email, password).json()
    new_temp = "Fresh-Temporary-Pass-2"
    reset = auth_env.request("POST", f"/users/{user_id}/reset-password", owner,
                             json={"temporary_password": new_temp})  # fmt: skip
    assert reset.status_code == 200 and reset.json()["must_change_password"] is True
    assert auth_env.request("GET", "/auth/me", session["access_token"]).status_code == 401
    assert login_as(auth_env, ws, email, password).status_code == 401
    assert login_as(auth_env, ws, email, new_temp).status_code == 200


def test_role_changes_and_user_creation_are_audited(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    user_id, _, _ = create_user(auth_env, owner, "staff")
    auth_env.request("PATCH", f"/users/{user_id}", owner, json={"role": "viewer"})
    auth_env.request("PATCH", f"/users/{user_id}", owner, json={"is_active": False})
    actions = {r[0] for r in auth_env.owner_sql("SELECT action FROM audit_log")}
    assert {"user.created", "user.role_changed", "user.disabled"} <= actions


# ----- tenant isolation over HTTP ---------------------------------------------------------------


def test_a_tenant_cannot_see_or_change_another_tenants_users_sessions_or_keys(auth_env):
    a, b = auth_env.workspace(), auth_env.workspace()
    token_a, token_b = auth_env.token(a), auth_env.token(b)
    key_b_id = make_key(auth_env, token_b, name="b", scopes=["api:read"])["id"]

    users_a = auth_env.request("GET", "/users", token_a).json()["users"]
    assert [u["id"] for u in users_a] == [str(a.user_id)]
    assert auth_env.request("GET", "/api-keys", token_a).json()["api_keys"] == []

    disable_b = auth_env.request(
        "PATCH", f"/users/{b.user_id}", token_a, json={"is_active": False}
    )
    assert disable_b.status_code == 404
    reset = auth_env.request("POST", f"/users/{b.user_id}/reset-password", token_a,
                             json={"temporary_password": "Temporary-Pass-Word-1"})  # fmt: skip
    assert reset.status_code == 404
    assert auth_env.request("DELETE", f"/api-keys/{key_b_id}", token_a).status_code == 404
    # nothing of B changed
    assert auth_env.request("GET", "/auth/me", token_b).status_code == 200
    assert auth_env.request("GET", "/api-keys", token_b).json()["api_keys"][0]["revoked_at"] is None
    # unknown ids look exactly the same as other tenants' ids
    missing = auth_env.request(
        "PATCH", f"/users/{uuid.uuid4()}", token_a, json={"is_active": False}
    )
    assert missing.status_code == 404 and missing.json() == {
        "error": {"code": "not_found", "message": "Not found"}}  # fmt: skip


# ----- API keys ----------------------------------------------------------------------------------


def make_key(env, token, **body):
    body = {"name": "agent", "scopes": ["agent:heartbeat"], **body}
    response = env.request("POST", "/api-keys", token, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_api_key_is_shown_once_and_only_a_hash_is_stored(auth_env):
    owner = auth_env.token(auth_env.workspace())
    created = make_key(auth_env, owner)
    key = created["key"]
    assert key.startswith("cpk_") and created["prefix"] == key.split("_")[1]

    listing = auth_env.request("GET", "/api-keys", owner)
    assert key not in listing.text and "key_hash" not in listing.text
    assert listing.json()["api_keys"][0]["prefix"] == created["prefix"]
    stored = auth_env.owner_sql("SELECT key_prefix, key_hash, label FROM api_keys")[0]
    assert stored[1] != key and key not in stored[1] and len(stored[1]) == 64


def test_api_key_works_and_reports_its_identity(auth_env):
    owner = auth_env.token(auth_env.workspace())
    key = make_key(auth_env, owner, name="front desk")["key"]
    response = auth_env.request("GET", "/agent/whoami", key)
    assert response.status_code == 200
    assert response.json()["name"] == "front desk"
    assert response.json()["scopes"] == ["agent:heartbeat"]
    assert response.headers["cache-control"] == "no-store"


def test_wrong_secret_with_a_valid_prefix_is_rejected(auth_env):
    owner = auth_env.token(auth_env.workspace())
    key = make_key(auth_env, owner)["key"]
    forged = key[:-5] + ("AAAAA" if not key.endswith("AAAAA") else "BBBBB")
    assert auth_env.request("GET", "/agent/whoami", forged).status_code == 401
    assert auth_env.request("GET", "/agent/whoami", "cpk_00000000_" + "A" * 43).status_code == 401


def test_revoked_key_is_rejected_immediately(auth_env):
    owner = auth_env.token(auth_env.workspace())
    created = make_key(auth_env, owner)
    assert auth_env.request("GET", "/agent/whoami", created["key"]).status_code == 200
    assert auth_env.request("DELETE", f"/api-keys/{created['id']}", owner).status_code == 204
    assert auth_env.request("GET", "/agent/whoami", created["key"]).status_code == 401
    again = auth_env.request("DELETE", f"/api-keys/{created['id']}", owner)
    assert again.status_code == 204  # revoking twice is harmless
    actions = [r[0] for r in auth_env.owner_sql("SELECT action FROM audit_log")]
    assert actions.count("apikey.revoked") == 1 and "apikey.created" in actions


def test_expired_key_is_rejected(auth_env):
    owner = auth_env.token(auth_env.workspace())
    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    created = make_key(auth_env, owner, expires_at=future)
    assert auth_env.request("GET", "/agent/whoami", created["key"]).status_code == 200
    auth_env.owner_sql("UPDATE api_keys SET expires_at = now() - interval '1 second'")
    assert auth_env.request("GET", "/agent/whoami", created["key"]).status_code == 401


def test_key_cannot_be_created_already_expired_or_with_bad_scopes(auth_env):
    owner = auth_env.token(auth_env.workspace())
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    for body in (
        {"name": "k", "scopes": ["agent:heartbeat"], "expires_at": past},
        {"name": "k", "scopes": ["admin:everything"]},
        {"name": "k", "scopes": []},
    ):
        assert auth_env.request("POST", "/api-keys", owner, json=body).status_code in (400, 422)


def test_scope_enforcement(auth_env):
    owner = auth_env.token(auth_env.workspace())
    narrow = make_key(auth_env, owner, scopes=["api:read"])["key"]
    wide = make_key(auth_env, owner, scopes=["api:read", "agent:heartbeat"])["key"]
    refused = auth_env.request("GET", "/agent/whoami", narrow)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "forbidden"
    assert auth_env.request("GET", "/agent/whoami", wide).status_code == 200


def test_key_bound_to_a_data_source(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    with tenant_session(ws.tenant_id, engine=auth_env.service.engine) as session:
        source = DataSource(tenant_id=ws.tenant_id, kind="tally", name="Tally")
        session.add(source)
        session.flush()
        source_id = source.id
    created = make_key(auth_env, owner, data_source_id=str(source_id))
    whoami = auth_env.request("GET", "/agent/whoami", created["key"]).json()
    assert whoami["data_source_id"] == str(source_id)

    principal = auth_env.service.authenticate_api_key(created["key"])
    assert principal.can_access_data_source(source_id) is True
    assert principal.can_access_data_source(uuid.uuid4()) is False

    unknown = auth_env.request("POST", "/api-keys", owner, json={
        "name": "k", "scopes": ["api:read"], "data_source_id": str(uuid.uuid4())})  # fmt: skip
    assert unknown.status_code == 404


def test_a_key_cannot_use_a_data_source_of_another_tenant(auth_env):
    a, b = auth_env.workspace(), auth_env.workspace()
    with tenant_session(b.tenant_id, engine=auth_env.service.engine) as session:
        foreign = DataSource(tenant_id=b.tenant_id, kind="csv", name="B's source")
        session.add(foreign)
        session.flush()
        foreign_id = foreign.id
    response = auth_env.request("POST", "/api-keys", auth_env.token(a), json={
        "name": "k", "scopes": ["api:read"], "data_source_id": str(foreign_id)})  # fmt: skip
    assert response.status_code == 404


def test_keys_and_user_tokens_are_not_interchangeable(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    key = make_key(auth_env, owner)["key"]
    for path in ("/auth/me", "/users", "/api-keys", "/auth/sessions"):
        assert auth_env.request("GET", path, key).status_code == 401, path
    assert auth_env.request("POST", "/auth/logout", key).status_code == 401
    assert auth_env.request("GET", "/agent/whoami", owner).status_code == 401


def test_last_used_at_is_written_at_most_once_a_minute(auth_env):
    owner = auth_env.token(auth_env.workspace())
    key = make_key(auth_env, owner)["key"]
    assert auth_env.owner_sql("SELECT last_used_at FROM api_keys")[0][0] is None
    auth_env.request("GET", "/agent/whoami", key)
    first = auth_env.owner_sql("SELECT last_used_at FROM api_keys")[0][0]
    assert first is not None
    time.sleep(0.05)
    auth_env.request("GET", "/agent/whoami", key)
    assert auth_env.owner_sql("SELECT last_used_at FROM api_keys")[0][0] == first  # throttled
    auth_env.owner_sql("UPDATE api_keys SET last_used_at = now() - interval '2 minutes'")
    auth_env.request("GET", "/agent/whoami", key)
    fresh = auth_env.owner_sql(
        "SELECT last_used_at > now() - interval '1 minute' FROM api_keys"
    )
    assert fresh[0][0] is True


# ----- first owner (command line) --------------------------------------------------------------


def test_create_owner_refuses_to_overwrite_and_needs_a_workspace(auth_env):
    from app.auth.errors import Conflict, NotFound

    ws = auth_env.workspace()
    with pytest.raises(Conflict):
        auth_env.service.create_owner(
            workspace=ws.slug, email=ws.email, name="Again", password=NEW_PASSWORD
        )
    with pytest.raises(NotFound):
        auth_env.service.create_owner(
            workspace="not-created", email="a@b.invalid", name="x", password=NEW_PASSWORD
        )
    assert auth_env.login(ws).status_code == 200  # the original owner is untouched


def test_cli_reads_the_password_from_stdin_and_reports_errors(auth_env, monkeypatch, capsys):
    import io

    from app import cli

    monkeypatch.setattr(cli, "build_auth_service", lambda settings: auth_env.service)
    monkeypatch.setattr(cli, "get_settings", lambda: auth_env.client.app.state.settings)
    monkeypatch.setattr("sys.stdin", io.StringIO(DEFAULT_PASSWORD + "\n"))
    argv = ["create-owner", "--workspace", "cli-co", "--email", "me@cli-co.invalid",
            "--create-workspace", "CLI Co", "--password-stdin"]  # fmt: skip
    assert cli.main(argv) == 0
    assert DEFAULT_PASSWORD not in capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", io.StringIO(DEFAULT_PASSWORD + "\n"))
    assert cli.main(argv) == 1  # second run refuses to overwrite
    assert "already exists" in capsys.readouterr().err
