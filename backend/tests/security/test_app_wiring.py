"""The security layer installed on a real FastAPI app: headers, limits, 422 hygiene, CORS, rate
limiting and /health/ready. No database: the counter store is replaced by an in-memory fake."""

from __future__ import annotations

import threading

import pytest
from fastapi import Depends, FastAPI, Request, Response
from fastapi.testclient import TestClient

from app.api import health
from app.config import Settings
from app.security.dependencies import enforce_limit, ip_limit
from app.security.errors import rate_limited
from app.security.install import install_security
from app.security.isolation import IsolationReport
from app.security.ratelimit import (
    SCOPE_LOGIN_IP,
    SCOPE_REFRESH_IP,
    SCOPE_USER,
    RateLimiter,
)
from app.security.strict import StrictModel

SECRET = "wiring-test-secret-key-000000000000000"
REAL_CLIENT = "203.0.113.7"


class MemoryStore:
    def __init__(self) -> None:
        self.counts: dict[tuple[str, int], int] = {}
        self.lock = threading.Lock()
        self.broken = False

    def hit(self, bucket: str, window_start: int) -> int:
        if self.broken:
            raise ConnectionError("down")
        with self.lock:
            self.counts[(bucket, window_start)] = self.counts.get((bucket, window_start), 0) + 1
            return self.counts[(bucket, window_start)]

    def purge(self, older_than: int) -> int:
        return 0


class Body(StrictModel):
    name: str
    count: int = 0


def make_settings(**overrides) -> Settings:
    values = {
        "environment": "local", "app_domain": "localhost", "secret_key": SECRET,
        "database_url": "postgresql+psycopg://owner:pw@localhost/x",
        "app_database_url": "postgresql+psycopg://runtime:pw@localhost/x",
        "max_request_body_bytes": 2048, "max_json_depth": 5, "max_json_list_length": 10,
        "cors_allowed_origins": "https://app.acme.in",
    }  # fmt: skip
    return Settings(**{**values, **overrides})


@pytest.fixture
def stack():
    settings = make_settings()
    app = FastAPI()
    app.state.settings = settings
    store = MemoryStore()
    clock = {"now": 1_800_000_020.0}
    install_security(app, settings)
    app.state.rate_limiter = RateLimiter(store, SECRET, lambda: clock["now"])  # replaces Postgres

    @app.get("/ping")
    def ping() -> dict:
        return {"ok": True}

    @app.post("/things")
    def create(body: Body) -> dict:
        return {"name": body.name}

    @app.get("/image")
    def image() -> Response:
        return Response(b"png", media_type="image/png", headers={"Cache-Control": "private"})

    @app.get("/boom")
    def boom() -> None:
        raise rate_limited(7)

    @app.post("/login", dependencies=[Depends(ip_limit(SCOPE_LOGIN_IP))])
    def login() -> dict:
        return {"ok": True}

    @app.post("/refresh", dependencies=[Depends(ip_limit(SCOPE_REFRESH_IP))])
    def refresh() -> dict:
        return {"ok": True}

    @app.get("/me")
    def me(request: Request) -> dict:  # a stand-in for an authenticated route
        enforce_limit(request, SCOPE_USER, "user-1", 3)
        return {"ok": True}

    client = TestClient(app, raise_server_exceptions=False)
    client.store, client.clock, client.app_ = store, clock, app
    return client


def via_proxy(real: str, forged: str | None = None) -> dict[str, str]:
    """What Caddy sends: the client's own X-Forwarded-For value, with the real address appended."""
    return {"X-Forwarded-For": f"{forged}, {real}" if forged else real}


# --- headers ---


@pytest.mark.parametrize("path", ["/ping", "/missing"])
def test_every_response_has_the_security_headers(stack, path):
    response = stack.get(path)
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["content-security-policy"] == "frame-ancestors 'none'"
    assert response.headers["cache-control"] == "no-store"
    assert "strict-transport-security" not in response.headers  # the edge sets HSTS


def test_a_route_can_override_cache_control_only(stack):
    response = stack.get("/image")
    assert response.headers["cache-control"] == "private"
    assert response.headers["x-content-type-options"] == "nosniff"


# --- request limits ---


def test_json_body_over_the_limit_is_413_with_the_standard_error(stack):
    response = stack.post("/things", json={"name": "x" * 3000})
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_a_streamed_body_without_content_length_is_413(stack):
    def chunks():
        for _ in range(10):
            yield b"a" * 500

    response = stack.post("/things", content=chunks(), headers={"Content-Type": "application/json"})
    assert response.status_code == 413


def test_wrong_content_type_is_415(stack):
    headers = {"Content-Type": "text/plain"}
    response = stack.post("/things", content=b'{"name": "x"}', headers=headers)
    assert response.status_code == 415
    assert response.json()["error"]["code"] == "unsupported_media_type"


def test_json_too_deep_or_with_a_long_list_is_422(stack):
    assert stack.post("/things", json={"a": [[[[[[1]]]]]]}).status_code == 422
    assert stack.post("/things", json={"name": "x", "l": list(range(11))}).status_code == 422


# --- 422 never echoes what the client sent ---


def test_validation_errors_do_not_echo_submitted_values(stack):
    response = stack.post("/things", json={"name": ["SECRET-VALUE-123"], "count": "SECRET-COUNT"})
    assert response.status_code == 422
    assert "SECRET-VALUE-123" not in response.text
    assert "SECRET-COUNT" not in response.text
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    # exactly P3's shape and fixed text: nothing the client sent (field names included) is echoed
    assert error == {"code": "validation_error", "message": "Invalid request body or parameters"}


def test_unknown_fields_are_rejected_and_their_values_not_echoed(stack):
    response = stack.post("/things", json={"name": "ok", "password": "SECRET-PASSWORD-XYZ"})
    assert response.status_code == 422
    assert "SECRET-PASSWORD-XYZ" not in response.text


def test_strings_are_trimmed(stack):
    assert stack.post("/things", json={"name": "  Acme  "}).json() == {"name": "Acme"}


# --- CORS ---


def test_an_allowed_origin_gets_exactly_that_origin_back_and_never_credentials(stack):
    response = stack.get("/ping", headers={"Origin": "https://app.acme.in"})
    assert response.headers["access-control-allow-origin"] == "https://app.acme.in"
    assert "access-control-allow-credentials" not in response.headers


def test_an_other_origin_gets_no_cors_headers(stack):
    response = stack.get("/ping", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in response.headers


def test_preflight_for_an_allowed_origin(stack):
    response = stack.options("/things", headers={
        "Origin": "https://app.acme.in", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,content-type",
    })  # fmt: skip
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://app.acme.in"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_with_no_allowlist_cors_is_off():
    settings = make_settings(cors_allowed_origins="")
    app = FastAPI()
    app.state.settings = settings
    install_security(app, settings)

    @app.get("/ping")
    def ping() -> dict:
        return {}

    response = TestClient(app).get("/ping", headers={"Origin": "https://app.acme.in"})
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize("bad", ["*", "https://*.acme.in", "https://acme.in/x"])
def test_a_wildcard_or_path_in_the_setting_is_refused_at_startup(bad):
    with pytest.raises(ValueError):
        make_settings(cors_allowed_origins=bad)


# --- the error handler and rate limiting ---


def test_a_security_error_becomes_the_standard_body_with_retry_after(stack):
    response = stack.get("/boom")
    assert response.status_code == 429
    assert response.headers["retry-after"] == "7"
    assert response.json()["error"]["code"] == "rate_limited"
    assert set(response.json()["error"]) == {"code", "message"}  # the same shape as P3


def test_login_is_limited_per_client_ip_with_retry_after(stack):
    headers = via_proxy(REAL_CLIENT)
    codes = [stack.post("/login", headers=headers).status_code for _ in range(22)]
    assert codes == [200] * 20 + [429] * 2
    blocked = stack.post("/login", headers=headers)
    assert blocked.headers["retry-after"] == "40"  # 20 s into the 60 s window
    assert blocked.json()["error"]["code"] == "rate_limited"


def test_another_client_ip_has_its_own_allowance(stack):
    for _ in range(21):
        stack.post("/login", headers=via_proxy(REAL_CLIENT))
    assert stack.post("/login", headers=via_proxy(REAL_CLIENT)).status_code == 429
    assert stack.post("/login", headers=via_proxy("198.51.100.9")).status_code == 200


def test_a_forged_x_forwarded_for_cannot_dodge_or_frame_another_client(stack):
    # The attacker sends a different forged first entry every time, hoping for fresh allowances.
    codes = [
        stack.post("/login", headers=via_proxy(REAL_CLIENT, forged=f"10.0.{i}.{i}")).status_code
        for i in range(22)
    ]
    assert codes == [200] * 20 + [429] * 2
    # ... and a forged entry naming a victim's address does not use up the victim's allowance.
    stack.post("/login", headers=via_proxy(REAL_CLIENT, forged="198.51.100.9"))
    assert stack.post("/login", headers=via_proxy("198.51.100.9")).status_code == 200


def test_login_and_refresh_have_separate_allowances(stack):
    for _ in range(21):
        stack.post("/login", headers=via_proxy(REAL_CLIENT))
    assert stack.post("/login", headers=via_proxy(REAL_CLIENT)).status_code == 429
    assert stack.post("/refresh", headers=via_proxy(REAL_CLIENT)).status_code == 200


def test_the_allowance_returns_in_the_next_window(stack):
    for _ in range(21):
        stack.post("/login", headers=via_proxy(REAL_CLIENT))
    assert stack.post("/login", headers=via_proxy(REAL_CLIENT)).status_code == 429
    stack.clock["now"] += 40
    assert stack.post("/login", headers=via_proxy(REAL_CLIENT)).status_code == 200


def test_login_fails_closed_with_503_when_the_counter_store_is_down(stack):
    stack.store.broken = True
    for path in ("/login", "/refresh"):
        response = stack.post(path, headers=via_proxy(REAL_CLIENT))
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "temporarily_unavailable"
        assert "retry-after" in response.headers


def test_authenticated_routes_fail_open_when_the_counter_store_is_down(stack):
    stack.store.broken = True
    assert stack.get("/me").status_code == 200


def test_authenticated_routes_are_limited_per_identity(stack):
    codes = [stack.get("/me").status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]


# --- /health/ready ---


def health_client(monkeypatch, report) -> TestClient:
    monkeypatch.setattr(health, "check_database", lambda: None)
    app = FastAPI()
    app.include_router(health.router)
    if report is not False:
        app.state.isolation_report = report
    return TestClient(app)


def test_ready_has_no_isolation_key_until_the_startup_check_ran(monkeypatch):
    body = health_client(monkeypatch, False).get("/health/ready").json()
    assert body == {"status": "ok", "database": "ok"}  # exactly what P1's own test expects


def test_ready_shows_the_isolation_result_without_table_or_role_names(monkeypatch):
    bad = IsolationReport(ok=False, problems=["role 'app' has BYPASSRLS"], tables_checked=12)
    body = health_client(monkeypatch, bad).get("/health/ready").json()
    assert body["tenant_isolation"] == {"ok": False, "problems": 1, "tables_checked": 12}
    assert "BYPASSRLS" not in str(body)
    good = IsolationReport(ok=True, tables_checked=12)
    assert health_client(monkeypatch, good).get("/health/ready").json()["tenant_isolation"]["ok"]
