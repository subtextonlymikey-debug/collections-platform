"""Application settings.

Single source of truth for configuration. Everything comes from environment variables;
nothing is hardcoded. Settings are validated once at startup and the process exits with a
readable message listing EVERY problem if something is missing or unsafe.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["local", "staging", "production"]

# Values that are fine on a developer laptop but must never reach staging/production.
PLACEHOLDER_MARKERS = ("local-dev-only", "change-me", "changeme", "replace-me", "example.com")

MIN_SECRET_KEY_LENGTH = 32


class ConfigError(RuntimeError):
    """Raised when the environment configuration is missing or invalid."""


class Settings(BaseSettings):
    # Empty strings (``VAR=``) count as "not set", so a blank required variable fails loudly.
    model_config = SettingsConfigDict(
        env_ignore_empty=True, extra="ignore", case_sensitive=False, frozen=True
    )

    # --- Identity -----------------------------------------------------------------
    environment: Environment
    app_domain: str
    log_level: Literal["debug", "info", "warning", "error"] = "info"
    release_version: str = "dev"
    service_name: str = "backend"

    # --- Database -----------------------------------------------------------------
    database_url: str

    # --- Security ------------------------------------------------------------------
    secret_key: SecretStr

    # --- Sentry ---------------------------------------------------------------------
    sentry_dsn: str | None = None
    sentry_traces_sample_rate: float = Field(default=0.0, ge=0.0, le=1.0)

    # --- WhatsApp (required outside local) -----------------------------------------------
    whatsapp_access_token: SecretStr | None = None
    whatsapp_phone_number_id: str | None = None
    whatsapp_business_account_id: str | None = None
    whatsapp_verify_token: SecretStr | None = None
    whatsapp_app_secret: SecretStr | None = None

    # --- Razorpay (required outside local) -------------------------------------------------
    razorpay_key_id: str | None = None
    razorpay_key_secret: SecretStr | None = None
    razorpay_webhook_secret: SecretStr | None = None

    @field_validator("log_level", mode="before")
    @classmethod
    def _lower_log_level(cls, value: object) -> object:
        return value.lower() if isinstance(value, str) else value

    @field_validator("secret_key")
    @classmethod
    def _check_secret_key(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < MIN_SECRET_KEY_LENGTH:
            raise ValueError(f"must be at least {MIN_SECRET_KEY_LENGTH} characters")
        return value

    @field_validator("database_url")
    @classmethod
    def _check_database_url(cls, value: str) -> str:
        if not value.startswith(("postgresql://", "postgresql+psycopg://")):
            raise ValueError("must start with postgresql+psycopg:// (PostgreSQL via psycopg 3)")
        return value

    @model_validator(mode="after")
    def _check_environment_rules(self) -> Settings:
        if self.environment == "local":
            return self

        problems: list[str] = []

        required: dict[str, object] = {
            "SENTRY_DSN": self.sentry_dsn,
            "WHATSAPP_ACCESS_TOKEN": self.whatsapp_access_token,
            "WHATSAPP_PHONE_NUMBER_ID": self.whatsapp_phone_number_id,
            "WHATSAPP_BUSINESS_ACCOUNT_ID": self.whatsapp_business_account_id,
            "WHATSAPP_VERIFY_TOKEN": self.whatsapp_verify_token,
            "WHATSAPP_APP_SECRET": self.whatsapp_app_secret,
            "RAZORPAY_KEY_ID": self.razorpay_key_id,
            "RAZORPAY_KEY_SECRET": self.razorpay_key_secret,
            "RAZORPAY_WEBHOOK_SECRET": self.razorpay_webhook_secret,
        }
        for name, value in required.items():
            if value is None:
                problems.append(f"{name} is required when ENVIRONMENT={self.environment}")

        checked: dict[str, str | None] = {
            "SECRET_KEY": self.secret_key.get_secret_value(),
            "DATABASE_URL": self.database_url,
            "APP_DOMAIN": self.app_domain,
        }
        for name, value in checked.items():
            if value and any(marker in value.lower() for marker in PLACEHOLDER_MARKERS):
                problems.append(f"{name} still contains a local/placeholder value")
        if self.app_domain.startswith(("http://", "https://")) or "/" in self.app_domain:
            problems.append("APP_DOMAIN must be a bare host name (no scheme, no path)")
        if self.app_domain == "localhost":
            problems.append("APP_DOMAIN must not be 'localhost' outside local")

        expected_prefix = "rzp_live_" if self.environment == "production" else "rzp_test_"
        if self.razorpay_key_id and not self.razorpay_key_id.startswith(expected_prefix):
            problems.append(
                f"RAZORPAY_KEY_ID must start with {expected_prefix} in {self.environment}"
            )

        if problems:
            raise ValueError("; ".join(problems))
        return self

    @property
    def is_production(self) -> bool:
        return self.environment == "production"


def format_validation_error(error: ValidationError) -> str:
    lines = ["Invalid configuration. Fix these environment variables and restart:"]
    for item in error.errors():
        location = ".".join(str(part) for part in item["loc"]).upper() or "SETTINGS"
        message = item["msg"].removeprefix("Value error, ")
        lines.append(f"  - {location}: {message}")
    lines.append("See .env.example for the full list of variables.")
    return "\n".join(lines)


@lru_cache
def get_settings() -> Settings:
    """Load settings once. Raises ConfigError with a readable message on any problem."""
    try:
        return Settings()  # type: ignore[call-arg]  # values come from the environment
    except ValidationError as error:
        raise ConfigError(format_validation_error(error)) from None
