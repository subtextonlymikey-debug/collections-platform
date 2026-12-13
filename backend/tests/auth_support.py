"""Fixtures for the P3 (authentication) tests. P3 owns this file; no P1/P2 test file is edited.

``auth_env`` builds on the existing ``make_database`` (a freshly migrated throw-away PostgreSQL
database, from tests/db/conftest.py) and ``make_settings`` fixtures. The tests that use it live in
tests/db/ so those fixtures are visible.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.auth.service import AuthService

if TYPE_CHECKING:
    from tests.db.conftest import Database

DEFAULT_PASSWORD = "Correct-Horse-Battery-7"


@dataclass
class Workspace:
    slug: str
    tenant_id: object
    email: str
    password: str
    user_id: object


@dataclass
class AuthEnv:
    client: TestClient
    service: AuthService
    database: Database
    responses: list  # every response body seen (for the "no secrets leak" test)

    def workspace(self, slug: str | None = None, password: str = DEFAULT_PASSWORD) -> Workspace:
        slug = slug or f"ws-{secrets.token_hex(4)}"
        email = f"owner@{slug}.invalid"
        user_id = self.service.create_owner(
            workspace=slug, email=email, name="Owner", password=password,
            create_workspace_name=f"Company {slug}",
        )  # fmt: skip
        with self.database.owner_engine.connect() as connection:
            tenant_id = connection.execute(
                text("SELECT id FROM tenants WHERE slug = :s"), {"s": slug}
            ).scalar_one()
        return Workspace(slug, tenant_id, email, password, user_id)

    def request(self, method: str, path: str, token: str | None = None, **kwargs):
        headers = dict(kwargs.pop("headers", {}))
        if token:
            headers["Authorization"] = f"Bearer {token}"
        response = self.client.request(method, path, headers=headers, **kwargs)
        self.responses.append(response.text)
        return response

    def login(self, ws: Workspace, password: str | None = None, **overrides):
        body = {
            "workspace": ws.slug, "email": ws.email,
            "password": password if password is not None else ws.password,
            "client_type": "native", **overrides,
        }  # fmt: skip
        return self.request("POST", "/auth/login", json=body)

    def token(self, ws: Workspace, password: str | None = None) -> str:
        response = self.login(ws, password)
        assert response.status_code == 200, response.text
        return response.json()["access_token"]

    def owner_sql(self, sql: str, **params):
        with self.database.owner_engine.begin() as connection:
            result = connection.execute(text(sql), params)
            return result.fetchall() if result.returns_rows else None


@pytest.fixture
def auth_env(make_database, make_settings) -> Iterator[AuthEnv]:
    db = make_database()  # fresh, migrated; dropped (with its engines) after the test
    from app.main import create_app  # imported late: it reads settings when first imported

    settings = make_settings(
        **{
            "ENVIRONMENT": "local",
            "DATABASE_URL": db.owner_url,
            "APP_DATABASE_URL": db.app_url,
            "ARGON2_TIME_COST": "2",
            "ARGON2_MEMORY_KIB": "19456",
            "ARGON2_PARALLELISM": "1",
            "REFRESH_COOKIE_PATH": "/auth/refresh",  # tests call the API without the /api prefix
            # P3/P4 tests are not about throttling: one fake client makes hundreds of requests.
            # P5's own tests lower these on the running app (tests/db/test_p5_wiring.py).
            "RATE_LIMIT_LOGIN_PER_MINUTE": "100000",
            "RATE_LIMIT_USER_PER_MINUTE": "100000",
            "RATE_LIMIT_API_KEY_PER_MINUTE": "100000",
        }
    )
    engine = db.app_engine
    app = create_app(settings, engine)
    with TestClient(app) as client:
        yield AuthEnv(client, app.state.auth, db, [])
