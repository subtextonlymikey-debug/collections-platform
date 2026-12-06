from __future__ import annotations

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


def test_debug_route_absent_in_production(make_settings, monkeypatch):
    monkeypatch.setattr("app.main.init_sentry", lambda _settings: False)
    prod = make_settings(
        ENVIRONMENT="production",
        APP_DOMAIN="app.acme.in",
        DATABASE_URL="postgresql+psycopg://u:p@db:5432/x",
        SECRET_KEY="k" * 40,
        SENTRY_DSN="https://key@o0.ingest.sentry.io/1",
        WHATSAPP_ACCESS_TOKEN="t",
        WHATSAPP_PHONE_NUMBER_ID="1",
        WHATSAPP_BUSINESS_ACCOUNT_ID="2",
        WHATSAPP_VERIFY_TOKEN="v",
        WHATSAPP_APP_SECRET="s",
        RAZORPAY_KEY_ID="rzp_live_abc",
        RAZORPAY_KEY_SECRET="s",
        RAZORPAY_WEBHOOK_SECRET="w",
    )
    client = TestClient(create_app(prod), raise_server_exceptions=False)
    assert client.get("/debug/sentry-error").status_code == 404
