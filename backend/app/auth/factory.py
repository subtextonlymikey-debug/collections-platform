from __future__ import annotations

from sqlalchemy.engine import Engine

from app.auth.passwords import get_password_service
from app.auth.service import AuthService
from app.auth.tokens import TokenService
from app.config import Settings


def build_auth_service(settings: Settings, engine: Engine | None = None) -> AuthService:
    passwords = get_password_service(
        settings.argon2_time_cost, settings.argon2_memory_kib, settings.argon2_parallelism
    )
    tokens = TokenService(settings.secret_key.get_secret_value(), settings.access_token_ttl_minutes)
    return AuthService(settings, passwords, tokens, engine)
