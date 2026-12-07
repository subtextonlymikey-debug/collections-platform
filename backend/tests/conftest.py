"""Test configuration. Dummy values are set BEFORE app modules are imported."""

from __future__ import annotations

import os

# Hermetic baseline environment (clearly fake values).
_BASE_ENV = {
    "ENVIRONMENT": "local",
    "APP_DOMAIN": "localhost",
    "DATABASE_URL": "postgresql+psycopg://test:ci-only@localhost:5432/test",
    "APP_DATABASE_URL": "postgresql+psycopg://test_rt:ci-only-rt@localhost:5432/test",
    "SECRET_KEY": "ci-only-secret-key-0000000000000000000000",
}
for _key, _value in _BASE_ENV.items():
    os.environ.setdefault(_key, _value)

import pytest  # noqa: E402

from app.config import Settings  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    """Tests must depend only on explicit values, never on the real process environment."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


@pytest.fixture
def base_env() -> dict[str, str]:
    return dict(_BASE_ENV)


@pytest.fixture
def make_settings():
    """Build Settings from an explicit dict (ignores the real process environment)."""

    def _make(**overrides: str) -> Settings:
        values = {**_BASE_ENV, **overrides}
        return Settings(**{key.lower(): value for key, value in values.items()})

    return _make
