from __future__ import annotations

from types import SimpleNamespace

from starlette.responses import Response

from app.api.auth import _set_refresh_cookie


def cookie_header(environment: str) -> str:
    settings = SimpleNamespace(
        refresh_token_ttl_days=30, refresh_cookie_path="/api/auth/refresh", environment=environment
    )
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))
    response = Response()
    _set_refresh_cookie(request, response, "token-value")
    return response.headers["set-cookie"].lower()


def test_cookie_is_secure_httponly_lax_and_path_limited_in_production():
    header = cookie_header("production")
    assert "secure" in header and "httponly" in header and "samesite=lax" in header
    assert "path=/api/auth/refresh" in header
    assert "max-age=2592000" in header


def test_cookie_is_secure_in_staging_and_not_in_local():
    assert "secure" in cookie_header("staging")
    assert "secure" not in cookie_header("local")
