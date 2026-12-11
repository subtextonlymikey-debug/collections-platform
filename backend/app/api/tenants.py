"""Workspace (tenant) profile, settings and holidays: the P4 endpoints.

Reading needs ``settings:read``, changing needs ``settings:manage`` (owner only). Everything is
scoped to the caller's own tenant by the token; nothing here accepts a tenant id from the client.
Every change is recorded as a security event in the same transaction as the change itself.
"""

from __future__ import annotations

from datetime import UTC, date
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Header, Request, Response
from fastapi.concurrency import run_in_threadpool

from app.auth.dependencies import client_info, get_auth_service, require
from app.auth.principals import UserPrincipal
from app.auth.service import AuthService, ClientInfo, record_event
from app.db import tenant_session
from app.tenants import limits, payloads
from app.tenants import service as tenants
from app.tenants.errors import PayloadTooLarge, PreconditionRequired

router = APIRouter(tags=["workspace settings"])

IfMatch = Annotated[str | None, Header()]


def _expected_version(if_match: str | None) -> int:
    version = payloads.parse_if_match(if_match)
    if version is None:
        raise PreconditionRequired()
    return version


def _etag(response: Response, version: int) -> None:
    response.headers["ETag"] = payloads.format_etag(version)


def _record(
    session: Any,
    principal: UserPrincipal,
    client: ClientInfo,
    action: str,
    entity: str,
    change: tenants.Change,
) -> None:
    """Security event for a change that really changed something (no event for a no-op)."""
    if change.changed:
        record_event(
            session, tenant_id=principal.tenant_id, user_id=principal.user_id, action=action,
            entity=entity, before=change.before, after=change.after, client=client,
        )  # fmt: skip


def _utc_iso(moment: Any) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- the tenant itself (read only) ---


@router.get("/tenant")
def read_tenant(
    principal: UserPrincipal = Depends(require("settings:read")),
    auth: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    with tenant_session(principal.tenant_id, engine=auth.engine) as session:
        return {"tenant": tenants.get_tenant(session, principal.tenant_id)}


# --- company profile ---


@router.get("/company")
def read_company(
    response: Response,
    principal: UserPrincipal = Depends(require("settings:read")),
    auth: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    with tenant_session(principal.tenant_id, engine=auth.engine) as session:
        view, version = tenants.get_company(session, principal.tenant_id)
    _etag(response, version)
    return {"company": view}


@router.put("/company")
def update_company(
    payload: Annotated[Any, Body()],
    response: Response,
    if_match: IfMatch = None,
    principal: UserPrincipal = Depends(require("settings:manage")),
    auth: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    expected = _expected_version(if_match)
    values = payloads.parse_company(payload)
    with tenant_session(principal.tenant_id, engine=auth.engine) as session:
        change = tenants.update_company(
            session, principal.tenant_id, expected_version=expected, values=values,
            user_id=principal.user_id,
        )  # fmt: skip
        _record(session, principal, client, "company.updated", "tenant_profile", change)
        view, version = tenants.get_company(session, principal.tenant_id)
    _etag(response, version)
    return {"company": view}


# --- logo ---


async def _read_logo_body(request: Request) -> bytes:
    """The body, refused as soon as it is larger than a logo may be (never buffered unbounded)."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limits.MAX_LOGO_BYTES:
        raise PayloadTooLarge(f"A logo may be at most {limits.MAX_LOGO_BYTES // 1024} KB")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limits.MAX_LOGO_BYTES:
            raise PayloadTooLarge(f"A logo may be at most {limits.MAX_LOGO_BYTES // 1024} KB")
    return bytes(body)


@router.put("/company/logo")
async def upload_logo(
    request: Request,
    response: Response,
    if_match: IfMatch = None,
    principal: UserPrincipal = Depends(require("settings:manage")),
    auth: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    expected = _expected_version(if_match)
    data = await _read_logo_body(request)
    declared = (request.headers.get("content-type") or "").split(";")[0].strip().lower() or None

    def work() -> tuple[dict[str, Any], int]:
        with tenant_session(principal.tenant_id, engine=auth.engine) as session:
            change = tenants.set_logo(
                session, principal.tenant_id, data=data, declared_type=declared,
                expected_version=expected, user_id=principal.user_id,
            )  # fmt: skip
            _record(session, principal, client, "company.logo_set", "tenant_profile", change)
            return tenants.get_company(session, principal.tenant_id)

    view, version = await run_in_threadpool(work)
    _etag(response, version)
    return {"company": view}


@router.get("/company/logo")
def download_logo(
    principal: UserPrincipal = Depends(require("settings:read")),
    auth: AuthService = Depends(get_auth_service),
) -> Response:
    with tenant_session(principal.tenant_id, engine=auth.engine) as session:
        data, content_type = tenants.get_logo(session, principal.tenant_id)
    return Response(
        content=data,
        media_type=content_type,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
            "Cache-Control": "no-store",
        },
    )


@router.delete("/company/logo")
def remove_logo(
    response: Response,
    principal: UserPrincipal = Depends(require("settings:manage")),
    auth: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    with tenant_session(principal.tenant_id, engine=auth.engine) as session:
        change = tenants.delete_logo(session, principal.tenant_id, user_id=principal.user_id)
        _record(session, principal, client, "company.logo_removed", "tenant_profile", change)
        view, version = tenants.get_company(session, principal.tenant_id)
    _etag(response, version)
    return {"company": view}


# --- settings ---


@router.get("/settings")
def read_settings(
    response: Response,
    principal: UserPrincipal = Depends(require("settings:read")),
    auth: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    with tenant_session(principal.tenant_id, engine=auth.engine) as session:
        view, version = tenants.get_settings_row(session, principal.tenant_id)
    _etag(response, version)
    return {"settings": view}


@router.put("/settings")
def update_settings(
    payload: Annotated[Any, Body()],
    response: Response,
    if_match: IfMatch = None,
    principal: UserPrincipal = Depends(require("settings:manage")),
    auth: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    expected = _expected_version(if_match)
    values = payloads.parse_settings(payload)
    with tenant_session(principal.tenant_id, engine=auth.engine) as session:
        change = tenants.update_settings(
            session, principal.tenant_id, expected_version=expected, values=values,
            user_id=principal.user_id,
        )  # fmt: skip
        _record(session, principal, client, "settings.updated", "tenant_settings", change)
        view, version = tenants.get_settings_row(session, principal.tenant_id)
    _etag(response, version)
    return {"settings": view}


@router.get("/settings/contact-window/check")
def check_contact_window(
    at: str | None = None,
    principal: UserPrincipal = Depends(require("settings:read")),
    auth: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    moment = payloads.parse_at_utc(at)
    with tenant_session(principal.tenant_id, engine=auth.engine) as session:
        allowed, next_allowed = tenants.check_contact_window(session, principal.tenant_id, moment)
    return {"allowed": allowed, "next_allowed_utc": _utc_iso(next_allowed)}


# --- holidays ---


@router.get("/holidays")
def list_holidays(
    principal: UserPrincipal = Depends(require("settings:read")),
    auth: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    with tenant_session(principal.tenant_id, engine=auth.engine) as session:
        return {"holidays": tenants.list_holidays(session, principal.tenant_id)}


@router.post("/holidays", status_code=201)
def add_holidays(
    payload: Annotated[Any, Body()],
    principal: UserPrincipal = Depends(require("settings:manage")),
    auth: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    items = payloads.parse_holidays(payload)
    with tenant_session(principal.tenant_id, engine=auth.engine) as session:
        change = tenants.add_holidays(session, principal.tenant_id, items)
        _record(session, principal, client, "holiday.added", "tenant_holiday", change)
        return {"holidays": tenants.list_holidays(session, principal.tenant_id)}


@router.delete("/holidays/{day}")
def delete_holiday(
    day: date,
    principal: UserPrincipal = Depends(require("settings:manage")),
    auth: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    with tenant_session(principal.tenant_id, engine=auth.engine) as session:
        change = tenants.delete_holiday(session, principal.tenant_id, day)
        _record(session, principal, client, "holiday.removed", "tenant_holiday", change)
        return {"holidays": tenants.list_holidays(session, principal.tenant_id)}
