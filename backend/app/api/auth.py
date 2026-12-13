from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field
from sqlalchemy import select

from app.auth.dependencies import (
    client_info,
    current_user,
    current_user_allow_password_change,
    get_auth_service,
)
from app.auth.errors import InvalidRefreshToken
from app.auth.principals import UserPrincipal
from app.auth.service import AuthService, ClientInfo, SessionTokens
from app.db import tenant_session
from app.models import Tenant
from app.security.dependencies import ip_limit
from app.security.ratelimit import SCOPE_LOGIN_IP, SCOPE_REFRESH_IP
from app.security.strict import ExactModel

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE = "refresh_token"


class LoginRequest(ExactModel):
    workspace: str = Field(min_length=1, max_length=63)
    email: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=256)
    # "web": refresh token only in an HttpOnly cookie. "native": also returned in the body.
    client_type: Literal["web", "native"] = "web"


class RefreshRequest(ExactModel):
    refresh_token: str | None = None  # bad tokens must give 401, not 422


class ChangePasswordRequest(ExactModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


def _set_refresh_cookie(request: Request, response: Response, token: str) -> None:
    settings = request.app.state.settings
    response.set_cookie(
        REFRESH_COOKIE,
        token,
        max_age=settings.refresh_token_ttl_days * 86400,
        path=settings.refresh_cookie_path,
        httponly=True,
        secure=settings.environment != "local",
        samesite="lax",
    )


def _session_body(tokens: SessionTokens, *, include_refresh: bool) -> dict[str, Any]:
    body: dict[str, Any] = {
        "access_token": tokens.access_token,
        "token_type": "Bearer",
        "expires_in": tokens.expires_in,
        "must_change_password": tokens.user["must_change_password"],
        "user": tokens.user,
    }
    if include_refresh:
        body["refresh_token"] = tokens.refresh_token
    return body


@router.post("/login", dependencies=[Depends(ip_limit(SCOPE_LOGIN_IP))])
def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    service: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    tokens = service.login(body.workspace, body.email, body.password, client)
    if body.client_type == "web":
        _set_refresh_cookie(request, response, tokens.refresh_token)
    return _session_body(tokens, include_refresh=body.client_type == "native")


@router.post("/refresh", dependencies=[Depends(ip_limit(SCOPE_REFRESH_IP))])
def refresh(
    request: Request,
    response: Response,
    body: RefreshRequest | None = None,
    service: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    from_body = body.refresh_token if body else None
    presented = from_body or request.cookies.get(REFRESH_COOKIE)
    if not presented:
        raise InvalidRefreshToken()
    tokens = service.refresh(presented, client)
    if from_body:
        return _session_body(tokens, include_refresh=True)  # non-browser client
    _set_refresh_cookie(request, response, tokens.refresh_token)
    return _session_body(tokens, include_refresh=False)


@router.post("/logout", status_code=204)
def logout(
    request: Request,
    principal: UserPrincipal = Depends(current_user_allow_password_change),
    service: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> Response:
    service.logout(principal.tenant_id, principal.user_id, principal.session_id, client)
    response = Response(status_code=204)
    response.delete_cookie(REFRESH_COOKIE, path=request.app.state.settings.refresh_cookie_path)
    return response


@router.post("/logout-all", status_code=204)
def logout_all(
    request: Request,
    principal: UserPrincipal = Depends(current_user_allow_password_change),
    service: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> Response:
    service.logout_all(principal.tenant_id, principal.user_id, client)
    response = Response(status_code=204)
    response.delete_cookie(REFRESH_COOKIE, path=request.app.state.settings.refresh_cookie_path)
    return response


@router.post("/change-password")
def change_password(
    body: ChangePasswordRequest,
    principal: UserPrincipal = Depends(current_user_allow_password_change),
    service: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    tokens = service.change_password(
        principal.tenant_id, principal.user_id, principal.session_id,
        body.current_password, body.new_password, client,
    )  # fmt: skip
    return _session_body(tokens, include_refresh=False)


@router.get("/me")
def me(
    principal: UserPrincipal = Depends(current_user),
    service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    with tenant_session(principal.tenant_id, engine=service.engine) as session:
        tenant = session.scalar(select(Tenant).where(Tenant.id == principal.tenant_id))
        workspace = {"id": tenant.id, "name": tenant.name, "slug": tenant.slug} if tenant else None
    return {
        "id": principal.user_id,
        "name": principal.name,
        "email": principal.email,
        "role": principal.role,
        "tenant": workspace,
        "permissions": sorted(principal.permissions),
    }


@router.get("/sessions")
def sessions(
    principal: UserPrincipal = Depends(current_user),
    service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    items = service.list_sessions(principal.tenant_id, principal.user_id)
    for item in items:
        item["current"] = item["id"] == principal.session_id
    return {"sessions": items}
