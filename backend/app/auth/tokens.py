"""Access tokens (JWT, HS256 only), refresh tokens and API keys."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt

from app.auth.permissions import ROLES

ISSUER = "platform-api"
AUDIENCE = "platform-clients"
ALGORITHM = "HS256"  # pinned: no other algorithm is ever accepted
CLOCK_SKEW_SECONDS = 30
CURRENT_KEY_ID = "v1"
REQUIRED_CLAIMS = ["sub", "tid", "role", "sid", "tv", "iss", "aud", "iat", "exp", "jti"]

API_KEY_PREFIX_LENGTH = 8
_API_KEY_PATTERN = re.compile(r"^cpk_([0-9a-f]{8})_[A-Za-z0-9_-]{43}$")


class TokenError(Exception):
    """The token is missing, malformed, expired or otherwise not acceptable."""


def derive_key(secret_key: str, purpose: str) -> bytes:
    """Separate keys per purpose, all derived from SECRET_KEY (never reused across purposes)."""
    return hmac.new(secret_key.encode(), purpose.encode(), hashlib.sha256).digest()


@dataclass(frozen=True)
class AccessClaims:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: str
    session_id: uuid.UUID
    token_version: int
    token_id: str


class TokenService:
    def __init__(self, secret_key: str, ttl_minutes: int) -> None:
        # kid -> key. Add "v2" here (and switch CURRENT_KEY_ID) to rotate the signing key.
        self._keys = {CURRENT_KEY_ID: derive_key(secret_key, "jwt-signing-v1")}
        self._ttl = timedelta(minutes=ttl_minutes)
        self.api_key_secret = derive_key(secret_key, "api-key-hash-v1")

    @property
    def ttl_seconds(self) -> int:
        return int(self._ttl.total_seconds())

    def issue_access_token(
        self,
        *,
        user_id: uuid.UUID,
        tenant_id: uuid.UUID,
        role: str,
        session_id: uuid.UUID,
        token_version: int,
        now: datetime | None = None,
    ) -> str:
        issued = now or datetime.now(UTC)
        payload = {
            "sub": str(user_id),
            "tid": str(tenant_id),
            "role": role,
            "sid": str(session_id),
            "tv": token_version,
            "iss": ISSUER,
            "aud": AUDIENCE,
            "iat": issued,
            "exp": issued + self._ttl,
            "jti": uuid.uuid4().hex,
        }
        headers = {"kid": CURRENT_KEY_ID}
        return jwt.encode(payload, self._keys[CURRENT_KEY_ID], algorithm=ALGORITHM, headers=headers)

    def decode_access_token(self, token: str) -> AccessClaims:
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != ALGORITHM:
                raise TokenError("algorithm not allowed")
            key = self._keys.get(header.get("kid", ""))
            if key is None:
                raise TokenError("unknown key id")
            claims = jwt.decode(
                token,
                key,
                algorithms=[ALGORITHM],
                audience=AUDIENCE,
                issuer=ISSUER,
                leeway=CLOCK_SKEW_SECONDS,
                options={"require": REQUIRED_CLAIMS},
            )
            role = claims["role"]
            if role not in ROLES or not isinstance(claims["tv"], int):
                raise TokenError("bad claims")
            return AccessClaims(
                user_id=uuid.UUID(claims["sub"]),
                tenant_id=uuid.UUID(claims["tid"]),
                role=role,
                session_id=uuid.UUID(claims["sid"]),
                token_version=claims["tv"],
                token_id=str(claims["jti"]),
            )
        except TokenError:
            raise
        except (jwt.PyJWTError, ValueError, TypeError, KeyError):
            raise TokenError("invalid token") from None


# ----- refresh tokens ---------------------------------------------------------------------


def generate_refresh_token(tenant_id: uuid.UUID) -> str:
    """``<tenant id hex>.<32 random bytes>``. The prefix only routes the lookup to the right
    tenant (the refresh endpoint is called before any tenant is known); the secret part is what
    protects the token. Only the SHA-256 hash of the whole string is stored."""
    return f"{tenant_id.hex}.{secrets.token_urlsafe(32)}"


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def parse_refresh_token(token: str) -> uuid.UUID | None:
    prefix, dot, secret = token.partition(".")
    if not dot or len(secret) < 40 or len(token) > 200:
        return None
    try:
        return uuid.UUID(hex=prefix)
    except ValueError:
        return None


# ----- API keys -----------------------------------------------------------------------------


def generate_api_key() -> tuple[str, str]:
    """Returns (full key, public prefix): ``cpk_<8 hex>_<32 random bytes base64url>``."""
    prefix = secrets.token_hex(API_KEY_PREFIX_LENGTH // 2)
    return f"cpk_{prefix}_{secrets.token_urlsafe(32)}", prefix


def parse_api_key(key: str) -> str | None:
    """The public prefix of a well-formed key, otherwise None."""
    match = _API_KEY_PATTERN.match(key)
    return match.group(1) if match else None


def hash_api_key(hmac_key: bytes, key: str) -> str:
    return hmac.new(hmac_key, key.encode(), hashlib.sha256).hexdigest()


def keys_match(expected_hash: str, hmac_key: bytes, presented_key: str) -> bool:
    return hmac.compare_digest(expected_hash, hash_api_key(hmac_key, presented_key))
