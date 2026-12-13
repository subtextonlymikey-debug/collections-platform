"""P5 wired into the real app: rate limits, the real client address, audit rows, GET /audit,
cross-tenant ids, strict bodies, size limits and the startup isolation report."""

from __future__ import annotations

import pytest

from app.auth.service import record_event
from app.db import tenant_session
from app.security.ratelimit import RateLimiter
from tests.auth_support import auth_env  # noqa: F401  (pytest fixture)
from tests.db.test_auth_api import create_user, make_key
from tests.db.test_tenants_api import team

pytestmark = pytest.mark.db

REAL = "203.0.113.7"
FIXED_NOW = 1_800_000_000 // 60 * 60 + 5  # five seconds into a window: no boundary surprises


def limits(env, **values) -> None:
    """Lower limits on the running app (Settings is frozen, so the app gets a copy)."""
    app = env.client.app
    app.state.settings = app.state.settings.model_copy(update=values)
    app.state.rate_limiter._clock = lambda: float(FIXED_NOW)


def login_body(ws, password=None):
    return {"workspace": ws.slug, "email": ws.email, "client_type": "native",
            "password": password or ws.password}  # fmt: skip


def post_login(env, ws, ip, password=None):
    return env.request("POST", "/auth/login", json=login_body(ws, password),
                       headers={"X-Forwarded-For": ip})  # fmt: skip


# --- rate limits ---------------------------------------------------------------------------


def test_login_is_limited_per_client_ip_and_other_clients_are_not(auth_env):
    ws = auth_env.workspace()
    limits(auth_env, rate_limit_login_per_minute=3)
    for _ in range(3):
        assert post_login(auth_env, ws, REAL, "wrong-password-1").status_code == 401
    blocked = post_login(auth_env, ws, REAL, "wrong-password-1")
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1
    assert blocked.json()["error"]["code"] == "rate_limited"
    assert post_login(auth_env, ws, "198.51.100.9").status_code == 200  # another client: fine


def test_a_forged_forwarded_for_prefix_does_not_dodge_the_limit(auth_env):
    ws = auth_env.workspace()
    limits(auth_env, rate_limit_login_per_minute=3)
    for n in range(3):  # Caddy appends the real address after whatever the client sent
        forged = f"198.51.100.{n + 1}, {REAL}"
        assert post_login(auth_env, ws, forged, "wrong-password-1").status_code == 401
    assert post_login(auth_env, ws, "198.51.100.99, " + REAL).status_code == 429


def test_refresh_has_its_own_limit_and_does_not_use_up_the_login_limit(auth_env):
    ws = auth_env.workspace()
    limits(auth_env, rate_limit_login_per_minute=3)
    headers = {"X-Forwarded-For": REAL}

    def refresh():
        return auth_env.request("POST", "/auth/refresh", json={"refresh_token": "junk"},
                                headers=headers)  # fmt: skip

    assert [refresh().status_code for _ in range(3)] == [401, 401, 401]
    assert refresh().status_code == 429
    assert post_login(auth_env, ws, REAL).status_code == 200  # login is a separate bucket


def test_authenticated_routes_are_limited_per_user(auth_env):
    token_a = auth_env.token(auth_env.workspace())
    token_b = auth_env.token(auth_env.workspace())
    limits(auth_env, rate_limit_user_per_minute=4)
    assert [auth_env.request("GET", "/auth/me", token_a).status_code for _ in range(4)] == [200] * 4
    blocked = auth_env.request("GET", "/auth/me", token_a)
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) >= 1
    assert auth_env.request("GET", "/auth/me", token_b).status_code == 200  # other user


def test_api_key_routes_are_limited_per_key(auth_env):
    owner = auth_env.token(auth_env.workspace())
    key_1, key_2 = make_key(auth_env, owner)["key"], make_key(auth_env, owner)["key"]
    limits(auth_env, rate_limit_api_key_per_minute=3)
    codes = [auth_env.request("GET", "/agent/whoami", key_1).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    assert auth_env.request("GET", "/agent/whoami", key_2).status_code == 200


def test_when_the_counter_store_is_down_login_fails_closed_and_the_rest_fails_open(auth_env):
    ws = auth_env.workspace()
    token = auth_env.token(ws)

    class DeadStore:
        def hit(self, bucket, window_start):
            raise ConnectionError("down")

        def purge(self, older_than):
            return 0

    app = auth_env.client.app
    secret = "unit-test-secret-key-0000000000000000"
    app.state.rate_limiter = RateLimiter(DeadStore(), secret, lambda: float(FIXED_NOW))
    login = post_login(auth_env, ws, REAL)
    assert login.status_code == 503  # brute force protection must not silently switch off
    assert auth_env.request("GET", "/auth/me", token).status_code == 200  # availability first


# --- the real client address and the audit trail -------------------------------------------


def test_audit_rows_store_the_real_client_ip_and_user_agent(auth_env):
    ws = auth_env.workspace()
    headers = {"X-Forwarded-For": f"198.51.100.1, {REAL}", "User-Agent": "TestAgent/1.0"}
    login = auth_env.request("POST", "/auth/login", json=login_body(ws), headers=headers)
    assert login.status_code == 200
    ip, agent = auth_env.owner_sql(
        "SELECT ip, user_agent FROM audit_log WHERE action = 'auth.login'"
    )[0]
    assert str(ip) == REAL  # not the proxy, not the forged first entry
    assert agent == "TestAgent/1.0"


def test_an_unusable_client_address_is_stored_as_null_not_rejected(auth_env):
    ws = auth_env.workspace()  # the test client's peer is "testclient": not an IP address
    assert auth_env.login(ws).status_code == 200
    assert auth_env.owner_sql("SELECT ip FROM audit_log WHERE action = 'auth.login'")[0][0] is None


def test_security_events_are_redacted_before_they_are_stored(auth_env):
    ws = auth_env.workspace()
    with tenant_session(ws.tenant_id, engine=auth_env.database.app_engine) as session:
        record_event(
            session, tenant_id=ws.tenant_id, user_id=ws.user_id, action="test.redaction",
            entity="test", after={"password": "hunter2-secret", "note": "token=abc123secret",
                                  "ok": "fine"},
        )  # fmt: skip
    after = auth_env.owner_sql("SELECT after FROM audit_log WHERE action = 'test.redaction'")[0][0]
    assert "hunter2-secret" not in str(after) and "abc123secret" not in str(after)
    assert after["ok"] == "fine"


# --- GET /audit ----------------------------------------------------------------------------


def test_audit_route_is_for_owner_and_accountant_only(auth_env):
    _, tokens = team(auth_env)
    codes = {role: auth_env.request("GET", "/audit", token).status_code
             for role, token in tokens.items()}  # fmt: skip
    assert codes == {"owner": 200, "accountant": 200, "staff": 403, "viewer": 403}
    assert auth_env.request("GET", "/audit").status_code == 401


def test_audit_route_shows_only_the_callers_tenant_newest_first_with_paging(auth_env):
    ws1, tokens1 = team(auth_env)
    ws2 = auth_env.workspace()
    auth_env.token(ws2)
    other = {str(r[0]) for r in auth_env.owner_sql(
        "SELECT id FROM audit_log WHERE tenant_id = :t", t=ws2.tenant_id)}  # fmt: skip
    assert other

    seen, cursor = [], None
    for _ in range(50):
        query = {"limit": "3", **({"cursor": cursor} if cursor else {})}
        page = auth_env.request("GET", "/audit", tokens1["owner"], params=query).json()
        seen += page["items"]
        cursor = page.get("next_cursor")
        if not cursor:
            break
    ids = [item["id"] for item in seen]
    assert len(ids) == len(set(ids)) > 3  # paging neither repeats nor skips
    assert not set(ids) & other  # nothing from the other workspace
    stamps = [item["created_at"] for item in seen]
    assert stamps == sorted(stamps, reverse=True)

    only_logins = auth_env.request(
        "GET", "/audit", tokens1["owner"], params={"action": "auth.login"}
    ).json()["items"]
    assert only_logins and {item["action"] for item in only_logins} == {"auth.login"}


# --- ids from another workspace are simply not found ---------------------------------------


def test_ids_from_another_workspace_give_404_and_change_nothing(auth_env):
    ws1, tokens1 = team(auth_env)
    owner1 = tokens1["owner"]
    victim_id, _, _ = create_user(auth_env, owner1, "staff")
    key_id = make_key(auth_env, owner1)["id"]
    auth_env.request("POST", "/holidays", owner1, json={"holiday_date": "2027-01-26", "name": "RD"})
    intruder = auth_env.token(auth_env.workspace())

    attempts = [
        ("PATCH", f"/users/{victim_id}", {"json": {"is_active": False}}),
        ("POST", f"/users/{victim_id}/reset-password",
         {"json": {"temporary_password": "Temporary-Pass-Word-9"}}),
        ("DELETE", f"/api-keys/{key_id}", {}),
        ("DELETE", "/holidays/2027-01-26", {}),
    ]  # fmt: skip
    for method, path, kwargs in attempts:
        assert auth_env.request(method, path, intruder, **kwargs).status_code == 404, path
    active = auth_env.owner_sql("SELECT is_active FROM users WHERE id = :i", i=victim_id)[0][0]
    revoked = auth_env.owner_sql("SELECT revoked_at FROM api_keys WHERE id = :i", i=key_id)[0][0]
    assert active is True and revoked is None
    assert "2027-01-26" in auth_env.request("GET", "/holidays", owner1).text  # still there


# --- strict bodies, size limits, headers, isolation report ---------------------------------


def test_unknown_fields_are_rejected_and_never_echoed(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    secret = "SECRET-EXTRA-VALUE-777"
    for path, token, body in (
        ("/auth/login", None, {**login_body(ws), "is_admin": secret}),
        ("/users", owner, {"name": "N", "email": "n@x.invalid", "role": "staff",
                           "temporary_password": "Temporary-Pass-Word-1", "x": secret}),
        ("/api-keys", owner, {"name": "k", "scopes": ["agent:heartbeat"], "x": secret}),
    ):  # fmt: skip
        response = auth_env.request("POST", path, token, json=body)
        assert response.status_code == 422, path
        assert secret not in response.text
        assert set(response.json()["error"]) == {"code", "message"}


def test_oversized_and_wrongly_typed_bodies_are_refused_before_any_work(auth_env):
    big_logo = auth_env.request("PUT", "/company/logo", content=b"\x00" * 300_000,
                                headers={"Content-Type": "image/png"})  # fmt: skip
    assert big_logo.status_code == 413  # refused before authentication even runs
    wrong_type = auth_env.request("POST", "/auth/login", content="a=b",
                                  headers={"Content-Type": "text/plain"})  # fmt: skip
    assert wrong_type.status_code == 415
    assert big_logo.headers["x-content-type-options"] == "nosniff"


def test_real_responses_carry_the_security_headers(auth_env):
    response = auth_env.request("GET", "/auth/me")
    assert response.status_code == 401
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-request-id"]


def test_the_startup_isolation_check_passes_on_the_real_schema(auth_env):
    report = auth_env.client.app.state.isolation_report
    assert report is not None and report.ok, getattr(report, "problems", report)
