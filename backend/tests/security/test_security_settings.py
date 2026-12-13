"""The P5 settings: defaults, bounds, and the CORS allowlist rules."""

from __future__ import annotations

import pytest

from app.config import Settings

BASE = {
    "environment": "local", "app_domain": "localhost", "secret_key": "s" * 40,
    "app_database_url": "postgresql+psycopg://runtime:pw@localhost/x",
}  # fmt: skip


def settings(**overrides) -> Settings:
    return Settings(**{**BASE, **overrides})


def test_defaults_match_the_documented_limits():
    s = settings()
    assert (s.rate_limit_login_per_minute, s.rate_limit_user_per_minute) == (20, 300)
    assert s.rate_limit_api_key_per_minute == 600
    assert s.trusted_proxy_hops == 1
    assert s.max_request_body_bytes == 1_048_576
    assert s.cors_origins == []  # CORS off unless an allowlist is configured


@pytest.mark.parametrize(
    ("field", "bad"),
    [("rate_limit_login_per_minute", 0), ("rate_limit_user_per_minute", -1),
     ("trusted_proxy_hops", -1), ("trusted_proxy_hops", 6), ("max_request_body_bytes", 10),
     ("max_json_depth", 1), ("max_json_list_length", 0)],
)
def test_out_of_range_values_are_refused(field, bad):
    with pytest.raises(ValueError):
        settings(**{field: bad})


def test_cors_origins_are_normalised():
    s = settings(cors_allowed_origins="https://App.Acme.in/, http://localhost:3000")
    assert s.cors_origins == ["https://app.acme.in", "http://localhost:3000"]


@pytest.mark.parametrize("bad", ["*", "https://*.acme.in", "https://acme.in/path", "acme.in"])
def test_cors_wildcards_and_paths_are_refused(bad):
    with pytest.raises(ValueError):
        settings(cors_allowed_origins=bad)
