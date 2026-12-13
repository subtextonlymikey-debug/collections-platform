"""Application settings.

Single source of truth for configuration. Everything comes from environment variables;
nothing is hardcoded. Settings are validated once at startup and the process exits with a
readable message listing EVERY problem if something is missing or unsafe.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

from app.security.cors import parse_origins

Environment = Literal["local", "staging", "production"]

# Values that are fine on a developer laptop but must never reach staging/production.
PLACEHOLDER_MARKERS = ("local-dev-only", "change-me", "changeme", "replace-me", "example.com")

MIN_SECRET_KEY_LENGTH = 32

logger = logging.getLogger(__name__)

# Integrations that do not exist in the code yet. They are OPTIONAL in every environment for
# now: an empty group only produces a startup warning. The task that builds each integration
# (WhatsApp: P11, Razorpay: P21) must make its own variables required at that point.
WHATSAPP_VARIABLES = (
    "WHATSAPP_ACCESS_TOKEN",
    "WHATSAPP_PHONE_NUMBER_ID",
    "WHATSAPP_BUSINESS_ACCOUNT_ID",
    "WHATSAPP_VERIFY_TOKEN",
    "WHATSAPP_APP_SECRET",
)
RAZORPAY_VARIABLES = (
    "RAZORPAY_KEY_ID",
    "RAZORPAY_KEY_SECRET",
    "RAZORPAY_WEBHOOK_SECRET",
)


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
    # database_url: OWNER / migration role. Used only by Alembic, so ONLY the one-shot "migrate"
    # service sets it. api and worker do not get it (a test enforces that), hence optional here.
    # app_database_url: RUNTIME role. Not the table owner, no BYPASSRLS, so row level
    # security always applies to it. The application engine uses this one.
    database_url: str | None = None
    app_database_url: str
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=10, ge=0, le=100)
    db_pool_timeout_seconds: int = Field(default=30, ge=1, le=300)
    db_pool_recycle_seconds: int = Field(default=1800, ge=30)
    db_statement_timeout_ms: int = Field(default=30000, ge=100)
    # Migrations give up instead of waiting for a lock longer than this (they would otherwise
    # queue behind, and then block, live traffic).
    migration_lock_timeout_ms: int = Field(default=5000, ge=100, le=600000)

    # --- Security ------------------------------------------------------------------
    secret_key: SecretStr

    # --- Request protection (P5) ---------------------------------------------------
    # Requests per minute per client. Login and refresh are counted per IP address, authenticated
    # routes per user, API-key routes per key (fixed windows: see docs/security.md).
    rate_limit_login_per_minute: int = Field(default=20, ge=1, le=100000)
    rate_limit_user_per_minute: int = Field(default=300, ge=1, le=100000)
    rate_limit_api_key_per_minute: int = Field(default=600, ge=1, le=100000)
    # How many reverse proxies we trust to append the client address to X-Forwarded-For.
    # 1 = Caddy in front of the api. 0 = no proxy: the header is ignored completely.
    trusted_proxy_hops: int = Field(default=1, ge=0, le=5)
    max_request_body_bytes: int = Field(default=1_048_576, ge=1024, le=64_000_000)
    max_logo_request_bytes: int = Field(default=270_000, ge=1024, le=64_000_000)
    max_json_depth: int = Field(default=20, ge=2, le=100)
    max_json_list_length: int = Field(default=1000, ge=1, le=100000)
    # Comma-separated exact origins (https://app.acme.in). Empty = CORS off. "*" is refused.
    cors_allowed_origins: str = ""

    # --- Authentication (P3) ---
    access_token_ttl_minutes: int = Field(default=15, ge=1, le=60)
    refresh_token_ttl_days: int = Field(default=30, ge=1, le=90)
    password_min_length: int = Field(default=12, ge=12, le=128)
    login_max_failures: int = Field(default=5, ge=1, le=20)
    login_lock_minutes: int = Field(default=15, ge=1, le=1440)
    # Argon2id parameters (library defaults; the floors follow the OWASP minimum).
    argon2_time_cost: int = Field(default=3, ge=2, le=10)
    argon2_memory_kib: int = Field(default=65536, ge=19456, le=1048576)
    argon2_parallelism: int = Field(default=4, ge=1, le=16)
    # Path the browser sends the refresh cookie to (the PUBLIC path, i.e. with the /api prefix).
    refresh_cookie_path: str = "/api/auth/refresh"

    # --- Sentry ---------------------------------------------------------------------
    sentry_dsn: str | None = None
    sentry_traces_sample_rate: float = Field(default=0.0, ge=0.0, le=1.0)

    # --- WhatsApp (optional until P11 builds it) -----------------------------------------
    whatsapp_access_token: SecretStr | None = None
    whatsapp_phone_number_id: str | None = None
    whatsapp_business_account_id: str | None = None
    whatsapp_verify_token: SecretStr | None = None
    whatsapp_app_secret: SecretStr | None = None

    # --- Razorpay (optional until P21 builds it) -----------------------------------------
    razorpay_key_id: str | None = None
    razorpay_key_secret: SecretStr | None = None
    razorpay_webhook_secret: SecretStr | None = None

    @field_validator("cors_allowed_origins")
    @classmethod
    def _check_cors_origins(cls, value: str) -> str:
        parse_origins(value)  # raises ValueError for "*", paths, wildcards, junk
        return value

    @property
    def cors_origins(self) -> list[str]:
        return parse_origins(self.cors_allowed_origins)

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

    @field_validator("database_url", "app_database_url")
    @classmethod
    def _check_database_url(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if not value.startswith(("postgresql://", "postgresql+psycopg://")):
            raise ValueError("must start with postgresql+psycopg:// (PostgreSQL via psycopg 3)")
        return value

    @model_validator(mode="after")
    def _check_database_roles_differ(self) -> Settings:
        # The whole point of the split: the runtime must NOT connect as the owner/migration
        # role, because owners and superusers are not held back by row level security.
        owner = make_url(self.database_url).username if self.database_url else None
        runtime = make_url(self.app_database_url).username
        if not runtime or not make_url(self.app_database_url).password:
            raise ValueError("APP_DATABASE_URL must contain a user name and a password")
        if owner is not None and owner == runtime:
            raise ValueError(
                "APP_DATABASE_URL must use a different database user than DATABASE_URL "
                "(the runtime role must not be the owner)"
            )
        return self

    @model_validator(mode="after")
    def _check_environment_rules(self) -> Settings:
        if self.environment == "local":
            return self

        problems: list[str] = []

        # Only Sentry is required for now. WhatsApp and Razorpay are optional until the
        # tasks that build them (P11, P21) make their own variables required.
        if self.sentry_dsn is None:
            problems.append(f"SENTRY_DSN is required when ENVIRONMENT={self.environment}")

        checked: dict[str, str | None] = {
            "SECRET_KEY": self.secret_key.get_secret_value(),
            "DATABASE_URL": self.database_url,
            "APP_DATABASE_URL": self.app_database_url,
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

    @property
    def is_local(self) -> bool:
        return self.environment == "local"

    def empty_optional_integrations(self) -> dict[str, list[str]]:
        """Names (never values) of empty variables, per integration. Empty list = all set."""
        values: dict[str, object] = {
            name: getattr(self, name.lower()) for name in WHATSAPP_VARIABLES + RAZORPAY_VARIABLES
        }
        groups = {"WhatsApp": WHATSAPP_VARIABLES, "Razorpay": RAZORPAY_VARIABLES}
        return {
            label: [name for name in names if values[name] is None]
            for label, names in groups.items()
        }


def warn_missing_integrations(settings: Settings) -> list[str]:
    """Log one warning per integration that has empty variables (staging/production only).

    Locally these are expected to be empty, so nothing is logged. Returns the integration
    names that were warned about.
    """
    if settings.is_local:
        return []
    warned: list[str] = []
    for label, empty in settings.empty_optional_integrations().items():
        if empty:
            warned.append(label)
            logger.warning(
                "%s is not configured: %s empty. Features that need it are unavailable.",
                label,
                ", ".join(empty),
            )
    return warned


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
