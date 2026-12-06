"""Agent settings from environment variables (see .env.example, "Windows agent" section)."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ConfigError(RuntimeError):
    pass


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(env_ignore_empty=True, extra="ignore", frozen=True)

    agent_api_url: str
    agent_environment: Literal["local", "staging", "production"]
    agent_log_level: Literal["debug", "info", "warning", "error"] = "info"
    agent_sentry_dsn: str | None = None

    @field_validator("agent_log_level", mode="before")
    @classmethod
    def _lower(cls, value: object) -> object:
        return value.lower() if isinstance(value, str) else value

    @field_validator("agent_api_url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("must start with http:// or https://")
        return value.rstrip("/")


@lru_cache
def get_settings() -> AgentSettings:
    try:
        return AgentSettings()  # type: ignore[call-arg]
    except ValidationError as error:
        lines = ["Invalid agent configuration. Fix these environment variables:"]
        for item in error.errors():
            name = ".".join(str(part) for part in item["loc"]).upper()
            lines.append(f"  - {name}: {item['msg'].removeprefix('Value error, ')}")
        raise ConfigError("\n".join(lines)) from None
