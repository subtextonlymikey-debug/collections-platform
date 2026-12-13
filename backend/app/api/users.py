from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import Field

from app.auth.dependencies import client_info, get_auth_service, require
from app.auth.principals import UserPrincipal
from app.auth.service import AuthService, ClientInfo
from app.security.strict import ExactModel

router = APIRouter(prefix="/users", tags=["users"])

RoleName = Literal["owner", "accountant", "staff", "viewer"]


class UserCreate(ExactModel):
    name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=254)
    role: RoleName
    temporary_password: str = Field(min_length=1, max_length=256)


class UserUpdate(ExactModel):
    role: RoleName | None = None
    is_active: bool | None = None


class PasswordReset(ExactModel):
    temporary_password: str = Field(min_length=1, max_length=256)


@router.get("")
def list_users(
    principal: UserPrincipal = Depends(require("users:manage")),
    service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    return {"users": service.list_users(principal.tenant_id)}


@router.post("", status_code=201)
def create_user(
    body: UserCreate,
    principal: UserPrincipal = Depends(require("users:manage")),
    service: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    return service.create_user(
        principal.tenant_id, principal.user_id, principal.role, name=body.name,
        email=body.email, role=body.role, temporary_password=body.temporary_password,
        client=client,
    )  # fmt: skip


@router.patch("/{user_id}")
def update_user(
    user_id: uuid.UUID,
    body: UserUpdate,
    principal: UserPrincipal = Depends(require("users:manage")),
    service: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    return service.update_user(
        principal.tenant_id, principal.user_id, principal.role, user_id,
        role=body.role, is_active=body.is_active, client=client,
    )  # fmt: skip


@router.post("/{user_id}/reset-password")
def reset_password(
    user_id: uuid.UUID,
    body: PasswordReset,
    principal: UserPrincipal = Depends(require("users:manage")),
    service: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    return service.reset_password(
        principal.tenant_id, principal.user_id, user_id, body.temporary_password, client
    )
