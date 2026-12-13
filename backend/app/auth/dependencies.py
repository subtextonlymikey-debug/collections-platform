"""FastAPI dependencies: who is calling, and may they do this?

Every non-public route must depend on ``current_user``, ``current_user_allow_password_change``,
``require(permission)`` or ``require_scope(scope)``. Each of those carries an ``auth_kind``
marker, and a test walks all routes and fails if a route has none (default deny).
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable

from fastapi import Depends, Request
from sqlalchemy import func, select

from app.auth.errors import (
    Forbidden,
    InvalidToken,
    NotAuthenticated,
    PasswordChangeRequired,
)
from app.auth.models import USERS, RefreshToken
from app.auth.permissions import permissions_for
from app.auth.principals import ApiKeyPrincipal, UserPrincipal
from app.auth.service import AuthService, ClientInfo
from app.auth.tokens import TokenError
from app.db import tenant_session
from app.models import Tenant, User
from app.security.context import clean_user_agent
from app.security.dependencies import client_ip_of, enforce_limit
from app.security.ratelimit import SCOPE_API_KEY, SCOPE_USER

API_KEY_MARKER = "cpk_"


def get_auth_service(request: Request) -> AuthService:
    return request.app.state.auth


def _valid_ip(host: str | None) -> str | None:
    """audit_log.ip is a PostgreSQL inet column: anything that is not an IP address (for example
    the test client's "testclient", or a unix socket) must be stored as NULL, never rejected."""
    try:
        return str(ipaddress.ip_address(host)) if host else None
    except ValueError:
        return None


def client_info(request: Request) -> ClientInfo:
    # Behind Caddy the TCP peer is always the proxy: the address comes from the trusted hop of
    # X-Forwarded-For (a forged prefix is ignored), never from the raw peer.
    return ClientInfo(
        ip=_valid_ip(client_ip_of(request)),
        user_agent=clean_user_agent(request.headers.get("user-agent")),
    )


def _bearer_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise NotAuthenticated()
    return token.strip()


def _authenticate_user(request: Request, *, allow_password_change: bool) -> UserPrincipal:
    cached = getattr(request.state, "principal", None)
    if cached is None:
        service = get_auth_service(request)
        token = _bearer_token(request)
        if token.startswith(API_KEY_MARKER):
            raise InvalidToken()  # an API key is never a user token
        try:
            claims = service.tokens.decode_access_token(token)
        except TokenError:
            raise InvalidToken() from None
        # The signature is valid, so the user id can be trusted: count the request BEFORE the
        # database work below (a flood is refused cheaply). Counted once per request.
        enforce_limit(
            request, SCOPE_USER, str(claims.user_id),
            request.app.state.settings.rate_limit_user_per_minute,
        )  # fmt: skip
        # Re-check the database on every request, inside the tenant named by the token: a
        # disabled user, a changed role or a revoked session takes effect immediately.
        with tenant_session(claims.tenant_id, engine=service.engine) as session:
            user = session.scalar(select(User).where(User.id == claims.user_id))
            state = session.execute(
                select(USERS.c.token_version, USERS.c.must_change_password).where(
                    USERS.c.id == claims.user_id
                )
            ).one_or_none()
            tenant = session.get(Tenant, claims.tenant_id)
            session_alive = session.scalar(
                select(RefreshToken.id)
                .where(
                    RefreshToken.family_id == claims.session_id,
                    RefreshToken.rotated_at.is_(None),
                    RefreshToken.revoked_at.is_(None),
                    RefreshToken.expires_at > func.now(),
                )
                .limit(1)
            )
            if (
                user is None
                or state is None
                or not user.is_active
                or user.role != claims.role
                or state.token_version != claims.token_version
                or tenant is None
                or tenant.status != "active"
                or session_alive is None
            ):
                raise InvalidToken()
            cached = UserPrincipal(
                user_id=user.id,
                tenant_id=user.tenant_id,
                role=user.role,
                session_id=claims.session_id,
                permissions=permissions_for(user.role),
                must_change_password=state.must_change_password,
                name=user.name,
                email=user.email,
            )
        request.state.principal = cached
    if cached.must_change_password and not allow_password_change:
        raise PasswordChangeRequired()
    return cached


def current_user(request: Request) -> UserPrincipal:
    """Any logged-in user (blocked until a temporary password has been changed)."""
    return _authenticate_user(request, allow_password_change=False)


def current_user_allow_password_change(request: Request) -> UserPrincipal:
    """Only for change-password and logout."""
    return _authenticate_user(request, allow_password_change=True)


current_user.auth_kind = "user"  # type: ignore[attr-defined]
current_user_allow_password_change.auth_kind = "user"  # type: ignore[attr-defined]


def require(permission: str) -> Callable[..., UserPrincipal]:
    """Dependency factory: ``Depends(require("invoices:write"))``. Default is deny."""

    def dependency(principal: UserPrincipal = Depends(current_user)) -> UserPrincipal:
        if permission not in principal.permissions:
            raise Forbidden()
        return principal

    dependency.auth_kind = "user"  # type: ignore[attr-defined]
    dependency.required_permission = permission  # type: ignore[attr-defined]
    return dependency


def require_scope(scope: str) -> Callable[..., ApiKeyPrincipal]:
    """Dependency factory for routes that accept API keys with a given scope."""

    def dependency(request: Request) -> ApiKeyPrincipal:
        token = _bearer_token(request)
        if not token.startswith(API_KEY_MARKER):
            raise InvalidToken()  # a user token is never an API key
        principal = get_auth_service(request).authenticate_api_key(token)
        enforce_limit(
            request, SCOPE_API_KEY, str(principal.key_id),
            request.app.state.settings.rate_limit_api_key_per_minute,
        )  # fmt: skip
        if scope not in principal.scopes:
            raise Forbidden()
        return principal

    dependency.auth_kind = "api_key"  # type: ignore[attr-defined]
    dependency.required_scope = scope  # type: ignore[attr-defined]
    return dependency
