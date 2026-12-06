from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings, format_validation_error

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_EXAMPLE = REPO_ROOT / ".env.example"


def read_env_example() -> str:
    # Inside the dev container only ./backend is mounted; CI runs these on the full checkout.
    if not ENV_EXAMPLE.exists():
        pytest.skip(".env.example is not visible from here (runs in CI)")
    return ENV_EXAMPLE.read_text(encoding="utf-8")

FULL_STAGING = {
    "ENVIRONMENT": "staging",
    "APP_DOMAIN": "staging.acme.in",
    "DATABASE_URL": "postgresql+psycopg://u:p4ss@postgres:5432/app",
    "SECRET_KEY": "s" * 48,
    "SENTRY_DSN": "https://key@o0.ingest.sentry.io/1",
    "WHATSAPP_ACCESS_TOKEN": "tok",
    "WHATSAPP_PHONE_NUMBER_ID": "111",
    "WHATSAPP_BUSINESS_ACCOUNT_ID": "222",
    "WHATSAPP_VERIFY_TOKEN": "verify",
    "WHATSAPP_APP_SECRET": "appsecret",
    "RAZORPAY_KEY_ID": "rzp_test_abc",
    "RAZORPAY_KEY_SECRET": "rzpsecret",
    "RAZORPAY_WEBHOOK_SECRET": "hook",
}


def build(values: dict[str, str]) -> Settings:
    return Settings(**{k.lower(): v for k, v in values.items()})


def test_local_needs_only_core_variables(make_settings):
    assert make_settings().environment == "local"


def test_missing_required_variable_fails(base_env):
    del base_env["DATABASE_URL"]
    with pytest.raises(ValidationError) as exc:
        build(base_env)
    assert "DATABASE_URL" in format_validation_error(exc.value)


def test_short_secret_key_rejected(base_env):
    base_env["SECRET_KEY"] = "short"
    with pytest.raises(ValidationError):
        build(base_env)


def test_non_postgres_url_rejected(base_env):
    base_env["DATABASE_URL"] = "mysql://u:p@h/db"
    with pytest.raises(ValidationError):
        build(base_env)


def test_complete_staging_config_is_valid():
    assert build(FULL_STAGING).environment == "staging"


def test_staging_requires_third_party_keys():
    values = {k: v for k, v in FULL_STAGING.items() if k != "RAZORPAY_KEY_SECRET"}
    with pytest.raises(ValidationError) as exc:
        build(values)
    assert "RAZORPAY_KEY_SECRET" in str(exc.value)


def test_placeholder_values_rejected_outside_local():
    values = {**FULL_STAGING, "SECRET_KEY": "local-dev-only-" + "x" * 40}
    with pytest.raises(ValidationError) as exc:
        build(values)
    assert "SECRET_KEY" in str(exc.value)


def test_staging_rejects_live_razorpay_keys():
    values = {**FULL_STAGING, "RAZORPAY_KEY_ID": "rzp_live_abc"}
    with pytest.raises(ValidationError):
        build(values)


def test_production_rejects_test_razorpay_keys():
    values = {**FULL_STAGING, "ENVIRONMENT": "production", "APP_DOMAIN": "app.acme.in"}
    with pytest.raises(ValidationError):
        build(values)


def test_domain_must_be_bare_host():
    values = {**FULL_STAGING, "APP_DOMAIN": "https://staging.acme.in"}
    with pytest.raises(ValidationError):
        build(values)


def test_env_example_lists_every_setting():
    """Guard: a new setting must be documented in .env.example."""
    text = read_env_example()
    documented = {
        line.split("=", 1)[0].strip()
        for line in text.splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    }
    # service_name is an internal constant, not operator-facing.
    missing = [
        name.upper() for name in Settings.model_fields if name != "service_name"
    ]
    missing = [name for name in missing if name not in documented]
    assert not missing, f"Add to .env.example: {missing}"


def test_env_example_database_url_matches_postgres_vars():
    values = {}
    for line in read_env_example().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    expected = (
        f"postgresql+psycopg://{values['POSTGRES_USER']}:{values['POSTGRES_PASSWORD']}"
        f"@postgres:5432/{values['POSTGRES_DB']}"
    )
    assert values["DATABASE_URL"] == expected


def test_env_example_has_no_real_looking_secrets():
    text = read_env_example()
    for line in text.splitlines():
        if line.startswith(("SENTRY_DSN=", "WHATSAPP_", "RAZORPAY_", "WEB_SENTRY_DSN=")):
            assert line.split("=", 1)[1] == "", f"must be empty in .env.example: {line}"
