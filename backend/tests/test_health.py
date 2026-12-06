from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


def test_health_returns_ok(make_settings):
    client = TestClient(create_app(make_settings()))
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["environment"] == "local"


def test_response_carries_request_id(make_settings):
    client = TestClient(create_app(make_settings()))
    response = client.get("/health", headers={"X-Request-ID": "abc-123"})
    assert response.headers["x-request-id"] == "abc-123"


def test_malformed_request_id_is_replaced(make_settings):
    client = TestClient(create_app(make_settings()))
    response = client.get("/health", headers={"X-Request-ID": "bad id with spaces!"})
    assert response.headers["x-request-id"] != "bad id with spaces!"
    assert len(response.headers["x-request-id"]) == 32


def test_ready_reports_503_when_database_down(make_settings, monkeypatch):
    def boom() -> None:
        raise ConnectionError("db down")

    monkeypatch.setattr("app.api.health.check_database", boom)
    client = TestClient(create_app(make_settings()))
    assert client.get("/health/ready").status_code == 503


def test_ready_ok_when_database_up(make_settings, monkeypatch):
    monkeypatch.setattr("app.api.health.check_database", lambda: None)
    client = TestClient(create_app(make_settings()))
    assert client.get("/health/ready").json() == {"status": "ok", "database": "ok"}


STAGING_ENV = {
    "ENVIRONMENT": "staging",
    "APP_DOMAIN": "staging.acme.in",
    "DATABASE_URL": "postgresql+psycopg://u:p@db:5432/x",
    "SECRET_KEY": "k" * 40,
    "SENTRY_DSN": "https://key@o0.ingest.sentry.io/1",
}
PRODUCTION_ENV = {**STAGING_ENV, "ENVIRONMENT": "production", "APP_DOMAIN": "app.acme.in"}
HIDDEN_PATHS = ["/docs", "/openapi.json", "/redoc", "/debug/sentry-error"]


def _client(make_settings, monkeypatch, **env):
    monkeypatch.setattr("app.main.init_sentry", lambda _settings: False)
    return TestClient(create_app(make_settings(**env)), raise_server_exceptions=False)


@pytest.mark.parametrize("env", [STAGING_ENV, PRODUCTION_ENV], ids=["staging", "production"])
@pytest.mark.parametrize("path", HIDDEN_PATHS)
def test_docs_and_debug_routes_hidden_outside_local(make_settings, monkeypatch, env, path):
    client = _client(make_settings, monkeypatch, **env)
    assert client.get(path).status_code == 404


def test_docs_and_debug_routes_available_in_local(make_settings, monkeypatch):
    client = _client(make_settings, monkeypatch)
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").status_code == 200
    # The route raises on purpose; the test client turns that into a 500, i.e. it is mounted.
    assert client.get("/debug/sentry-error").status_code == 500


@pytest.mark.parametrize("env", [STAGING_ENV, PRODUCTION_ENV], ids=["staging", "production"])
def test_health_still_works_outside_local(make_settings, monkeypatch, env):
    client = _client(make_settings, monkeypatch, **env)
    assert client.get("/health").status_code == 200


def test_startup_warns_about_missing_integrations(make_settings, monkeypatch):
    calls = []
    monkeypatch.setattr("app.main.warn_missing_integrations", lambda s: calls.append(s))
    _client(make_settings, monkeypatch, **STAGING_ENV)
    assert len(calls) == 1 and calls[0].environment == "staging"
