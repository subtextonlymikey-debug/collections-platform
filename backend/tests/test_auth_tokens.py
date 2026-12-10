from __future__ import annotations

import base64
import json
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.auth.tokens import (
    AUDIENCE,
    ISSUER,
    TokenError,
    TokenService,
    derive_key,
    generate_api_key,
    generate_refresh_token,
    hash_api_key,
    hash_refresh_token,
    keys_match,
    parse_api_key,
    parse_refresh_token,
)

SECRET = "unit-test-secret-key-0123456789abcdef0123"
IDS = {"user_id": uuid.uuid4(), "tenant_id": uuid.uuid4(), "session_id": uuid.uuid4()}


@pytest.fixture
def tokens() -> TokenService:
    return TokenService(SECRET, ttl_minutes=15)


def issue(tokens, **overrides):
    values = {**IDS, "role": "owner", "token_version": 3, **overrides}
    return tokens.issue_access_token(**values)


def forge(payload_overrides=None, *, key=None, algorithm="HS256", headers=None, drop=()):
    now = datetime.now(UTC)
    payload = {
        "sub": str(IDS["user_id"]), "tid": str(IDS["tenant_id"]), "role": "owner",
        "sid": str(IDS["session_id"]), "tv": 3, "iss": ISSUER, "aud": AUDIENCE,
        "iat": now, "exp": now + timedelta(minutes=5), "jti": "x",
        **(payload_overrides or {}),
    }  # fmt: skip
    for name in drop:
        payload.pop(name)
    key = key or derive_key(SECRET, "jwt-signing-v1")
    headers = {"kid": "v1"} if headers is None else headers  # {} means "no kid at all"
    return jwt.encode(payload, key, algorithm=algorithm, headers=headers)


def test_round_trip(tokens):
    claims = tokens.decode_access_token(issue(tokens))
    assert claims.user_id == IDS["user_id"]
    assert claims.tenant_id == IDS["tenant_id"]
    assert claims.role == "owner"
    assert claims.session_id == IDS["session_id"]
    assert claims.token_version == 3


def test_header_has_kid_and_pinned_algorithm(tokens):
    header = jwt.get_unverified_header(issue(tokens))
    assert header["alg"] == "HS256"
    assert header["kid"] == "v1"


def test_lifetime_is_the_configured_ttl(tokens):
    claims = jwt.decode(issue(tokens), options={"verify_signature": False})
    assert claims["exp"] - claims["iat"] == 15 * 60
    assert tokens.ttl_seconds == 900


def test_expired_token_is_rejected(tokens):
    past = datetime.now(UTC) - timedelta(minutes=16)
    with pytest.raises(TokenError):
        tokens.decode_access_token(issue(tokens, now=past))


def test_clock_skew_of_30_seconds_is_tolerated(tokens):
    just_expired = datetime.now(UTC) - timedelta(minutes=15, seconds=10)
    tokens.decode_access_token(issue(tokens, now=just_expired))
    with pytest.raises(TokenError):
        tokens.decode_access_token(issue(tokens, now=datetime.now(UTC) - timedelta(minutes=16)))


def test_tampered_payload_is_rejected(tokens):
    header, payload, signature = issue(tokens).split(".")
    data = json.loads(base64.urlsafe_b64decode(payload + "=="))
    data["role"] = "owner"
    data["sub"] = str(uuid.uuid4())
    forged = base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    with pytest.raises(TokenError):
        tokens.decode_access_token(f"{header}.{forged}.{signature}")


def test_wrong_signing_key_is_rejected(tokens):
    with pytest.raises(TokenError):
        tokens.decode_access_token(forge(key=b"x" * 32))


def test_algorithm_none_is_rejected(tokens):
    def b64(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    payload = {
        "sub": str(IDS["user_id"]), "tid": str(IDS["tenant_id"]), "role": "owner",
        "sid": str(IDS["session_id"]), "tv": 3, "iss": ISSUER, "aud": AUDIENCE,
        "iat": 1, "exp": 4102444800, "jti": "x",
    }  # fmt: skip
    unsigned = f"{b64({'alg': 'none', 'typ': 'JWT', 'kid': 'v1'})}.{b64(payload)}."
    with pytest.raises(TokenError):
        tokens.decode_access_token(unsigned)


@pytest.mark.parametrize("algorithm", ["HS384", "HS512"])
def test_other_hmac_algorithms_are_rejected(tokens, algorithm):
    with pytest.raises(TokenError):
        tokens.decode_access_token(forge(algorithm=algorithm))


def test_wrong_audience_or_issuer_is_rejected(tokens):
    with pytest.raises(TokenError):
        tokens.decode_access_token(forge({"aud": "someone-else"}))
    with pytest.raises(TokenError):
        tokens.decode_access_token(forge({"iss": "someone-else"}))


@pytest.mark.parametrize(
    "claim", ["sub", "tid", "role", "sid", "tv", "iss", "aud", "iat", "exp", "jti"]
)
def test_every_claim_is_required(tokens, claim):
    with pytest.raises(TokenError):
        tokens.decode_access_token(forge(drop=(claim,)))


def test_unknown_key_id_or_missing_kid_is_rejected(tokens):
    with pytest.raises(TokenError):
        tokens.decode_access_token(forge(headers={"kid": "v9"}))
    with pytest.raises(TokenError):
        tokens.decode_access_token(forge(headers={}))


@pytest.mark.parametrize(
    "override",
    [{"role": "superadmin"}, {"sub": "not-a-uuid"}, {"tid": "nope"}, {"tv": "3"}],
)
def test_bad_claim_values_are_rejected(tokens, override):
    with pytest.raises(TokenError):
        tokens.decode_access_token(forge(override))


@pytest.mark.parametrize("garbage", ["", "abc", "a.b.c", "Bearer x", "x" * 5000])
def test_garbage_is_rejected(tokens, garbage):
    with pytest.raises(TokenError):
        tokens.decode_access_token(garbage)


def test_a_different_secret_cannot_validate_tokens():
    other = TokenService("a-completely-different-secret-key-000000000", 15)
    with pytest.raises(TokenError):
        other.decode_access_token(issue(TokenService(SECRET, 15)))


# ----- refresh tokens and API keys ----------------------------------------------------------


def test_refresh_token_format_and_hash():
    tenant = uuid.uuid4()
    token = generate_refresh_token(tenant)
    assert parse_refresh_token(token) == tenant
    assert generate_refresh_token(tenant) != token
    digest = hash_refresh_token(token)
    assert len(digest) == 64 and token not in digest
    assert digest == hash_refresh_token(token)


@pytest.mark.parametrize("bad", ["", "nodot", "zzzz.abc", ".abc", "a" * 32 + ".short", "x" * 300])
def test_malformed_refresh_tokens_are_rejected(bad):
    assert parse_refresh_token(bad) is None


def test_api_key_format():
    key, prefix = generate_api_key()
    assert key.startswith(f"cpk_{prefix}_")
    assert len(prefix) == 8
    assert parse_api_key(key) == prefix
    assert generate_api_key()[0] != key


@pytest.mark.parametrize(
    "bad",
    ["", "cpk_", "cpk_zzzzzzzz_" + "A" * 43, "abc_12345678_" + "A" * 43, "cpk_12345678_short"],
)
def test_malformed_api_keys_are_rejected(bad):
    assert parse_api_key(bad) is None


def test_api_key_hash_is_keyed_and_constant_time_comparable():
    key, _ = generate_api_key()
    hmac_key = derive_key(SECRET, "api-key-hash-v1")
    stored = hash_api_key(hmac_key, key)
    assert len(stored) == 64 and key not in stored
    assert keys_match(stored, hmac_key, key) is True
    assert keys_match(stored, hmac_key, key + "x") is False
    other_key = derive_key("another-secret-0123456789abcdef0123456", "api-key-hash-v1")
    assert keys_match(stored, other_key, key) is False


def test_derived_keys_differ_per_purpose():
    assert derive_key(SECRET, "jwt-signing-v1") != derive_key(SECRET, "api-key-hash-v1")
