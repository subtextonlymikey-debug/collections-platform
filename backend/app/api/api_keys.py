from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import Field, field_validator

from app.auth.dependencies import client_info, get_auth_service, require
from app.auth.principals import UserPrincipal
from app.auth.service import AuthService, ClientInfo
from app.security.strict import ExactModel

router = APIRouter(prefix="/api-keys", tags=["api-keys"])


class ApiKeyCreate(ExactModel):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(min_length=1, max_length=10)
    data_source_id: uuid.UUID | None = None
    expires_at: datetime | None = None

    @field_validator("expires_at")
    @classmethod
    def _assume_utc(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value


@router.get("")
def list_api_keys(
    principal: UserPrincipal = Depends(require("apikeys:manage")),
    service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    return {"api_keys": service.list_api_keys(principal.tenant_id)}


@router.post("", status_code=201)
def create_api_key(
    body: ApiKeyCreate,
    principal: UserPrincipal = Depends(require("apikeys:manage")),
    service: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    """The response contains the full key. It is shown this once and cannot be retrieved later."""
    return service.create_api_key(
        principal.tenant_id, principal.user_id, name=body.name, scopes=body.scopes,
        data_source_id=body.data_source_id, expires_at=body.expires_at, client=client,
    )  # fmt: skip


@router.delete("/{key_id}", status_code=204)
def revoke_api_key(
    key_id: uuid.UUID,
    principal: UserPrincipal = Depends(require("apikeys:manage")),
    service: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> Response:
    service.revoke_api_key(principal.tenant_id, principal.user_id, key_id, client)
    return Response(status_code=204)
