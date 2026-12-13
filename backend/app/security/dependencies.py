"""FastAPI glue for rate limiting. Wiring (P3 routes) uses these; nothing here imports P3.

``enforce_limit`` counts one request and raises ``SecurityError`` 429 (with Retry-After) when the
limit is exceeded, or 503 when a fail-closed scope's counter store is down.
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Request

from app.security.client_ip import rate_limit_subject, resolve_client_ip
from app.security.errors import SecurityError, rate_limit_unavailable, rate_limited
from app.security.ratelimit import (
    SCOPE_LOGIN_IP,
    SCOPE_REFRESH_IP,
    RateLimiter,
    RateLimitUnavailable,
)


def client_ip_of(request: Request) -> str | None:
    hops = request.app.state.settings.trusted_proxy_hops
    peer = request.client.host if request.client else None
    return resolve_client_ip(peer, request.headers.get("x-forwarded-for"), hops)


def enforce_limit(
    request: Request, scope: str, identifier: str, limit: int, *, fail_closed: bool | None = None
) -> None:
    limiter: RateLimiter = request.app.state.rate_limiter
    try:
        decision = limiter.check(scope, identifier, limit, fail_closed=fail_closed)
    except RateLimitUnavailable:
        raise rate_limit_unavailable() from None
    if not decision.allowed:
        raise rate_limited(decision.retry_after)


def ip_limit(scope: str) -> Callable[[Request], None]:
    """A dependency for routes that have no identity yet (login, refresh): limit by client IP.
    Fail-closed for SCOPE_LOGIN_IP and SCOPE_REFRESH_IP (the scope's default policy)."""
    if scope not in (SCOPE_LOGIN_IP, SCOPE_REFRESH_IP):
        raise ValueError("ip_limit is for the login and refresh scopes")

    def dependency(request: Request) -> None:
        limit = request.app.state.settings.rate_limit_login_per_minute
        enforce_limit(request, scope, rate_limit_subject(client_ip_of(request)), limit)

    return dependency


__all__ = ["SecurityError", "client_ip_of", "enforce_limit", "ip_limit"]
