"""Customers ("parties"): the P7 endpoints.

Reading needs ``parties:read``, changing needs ``parties:write``, merging needs ``parties:merge``
(owner and accountant), which also lets a caller see deleted parties. The tenant ALWAYS comes
from the token; nothing here accepts a tenant id from the client, and another tenant's party id
answers 404 exactly like a missing one. Every change writes its security event in the same
transaction (see ``app.parties.service``).

Request bodies are parsed here as JSON with repeated keys, NaN and bad UTF-8 refused, then
validated by the pure ``app.parties.schemas``. Nothing is logged by this module.
"""

from __future__ import annotations

import json
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request, Response

from app.auth.dependencies import client_info, get_auth_service, require
from app.auth.errors import Forbidden
from app.auth.principals import UserPrincipal
from app.auth.service import AuthService, ClientInfo
from app.parties import schemas, service
from app.parties.query import parse_duplicate_query, parse_party_query
from app.parties.service import Actor, party_view
from app.tenants import payloads
from app.tenants.errors import PreconditionRequired
from app.tenants.validation import ValidationFailure

router = APIRouter(prefix="/parties", tags=["parties"])

IfMatch = Annotated[str | None, Header()]


def _no_repeated_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for key, value in pairs:
        if key in found:
            raise ValueError("repeated key")
        found[key] = value
    return found


def _no_constant(_: str) -> None:
    raise ValueError("NaN and Infinity are not JSON")


async def json_body(request: Request) -> object:
    """The JSON body, strictly: a repeated key, NaN or Infinity, bad UTF-8 or bad JSON is a 422
    (the middleware has already limited size, depth and content type)."""
    raw = await request.body()
    try:
        return json.loads(raw, object_pairs_hook=_no_repeated_keys, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        pass
    raise ValidationFailure("body", "must be valid JSON without repeated keys")


def _expected_version(if_match: str | None) -> int:
    version = payloads.parse_if_match(if_match)
    if version is None:
        raise PreconditionRequired()
    return version


def _etag(response: Response, row: Any) -> None:
    response.headers["ETag"] = payloads.format_etag(row.version)


def _privileged(principal: UserPrincipal) -> bool:
    """May see deleted parties: the same two roles that may merge."""
    return "parties:merge" in principal.permissions


def _actor(principal: UserPrincipal, client: ClientInfo) -> Actor:
    return Actor(principal.user_id, client)


# --- list, search, duplicates (declared BEFORE /{party_id}) ---


@router.get("")
def list_parties(
    request: Request,
    principal: UserPrincipal = Depends(require("parties:read")),
    auth: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    query = parse_party_query(request.query_params.multi_items())
    if query.include_deleted and not _privileged(principal):
        raise Forbidden()
    page, next_cursor = service.transact(
        auth.engine, principal.tenant_id,
        lambda session: service.list_parties(session, principal.tenant_id, query),
    )  # fmt: skip
    return {"items": [party_view(row) for row in page], "next_cursor": next_cursor}


@router.get("/duplicates")
def list_duplicates(
    request: Request,
    principal: UserPrincipal = Depends(require("parties:read")),
    auth: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    reason, limit = parse_duplicate_query(request.query_params.multi_items())
    groups = service.transact(
        auth.engine, principal.tenant_id,
        lambda session: service.find_duplicates(session, principal.tenant_id, reason),
    )  # fmt: skip
    return {
        "groups": [
            {"reason": group.reason, "party_ids": [str(i) for i in group.ids]}
            for group in groups[:limit]
        ],
        "truncated": len(groups) > limit,
    }


@router.post("/merge")
def merge_parties(
    response: Response,
    principal: UserPrincipal = Depends(require("parties:merge")),
    auth: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
    body: object = Depends(json_body),
) -> dict[str, Any]:
    survivor_id, merge_ids = schemas.parse_merge(body)
    result = service.transact(
        auth.engine, principal.tenant_id,
        lambda session: service.merge_parties(
            session, principal.tenant_id, survivor_id, merge_ids, _actor(principal, client)
        ),
    )  # fmt: skip
    _etag(response, result.survivor)
    return {
        "party": party_view(result.survivor),
        "merged_ids": [str(party_id) for party_id in result.merged_ids],
        "moved": result.moved,
    }


# --- create ---


@router.post("", status_code=201)
def create_party(
    response: Response,
    principal: UserPrincipal = Depends(require("parties:write")),
    auth: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
    body: object = Depends(json_body),
) -> dict[str, Any]:
    values = schemas.parse_create(body)
    row = service.transact(
        auth.engine, principal.tenant_id,
        lambda session: service.create_party(
            session, principal.tenant_id, values, _actor(principal, client)
        ),
    )  # fmt: skip
    _etag(response, row)
    return {"party": party_view(row)}


# --- one party ---


@router.get("/{party_id}")
def read_party(
    party_id: uuid.UUID,
    response: Response,
    principal: UserPrincipal = Depends(require("parties:read")),
    auth: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    row = service.transact(
        auth.engine, principal.tenant_id,
        lambda session: service.get_party(
            session, principal.tenant_id, party_id, can_see_deleted=_privileged(principal)
        ),
    )  # fmt: skip
    _etag(response, row)
    return {"party": party_view(row)}


@router.patch("/{party_id}")
def update_party(
    party_id: uuid.UUID,
    response: Response,
    if_match: IfMatch = None,
    principal: UserPrincipal = Depends(require("parties:write")),
    auth: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
    body: object = Depends(json_body),
) -> dict[str, Any]:
    expected = _expected_version(if_match)
    values = schemas.parse_patch(body)
    row, _changed = service.transact(
        auth.engine, principal.tenant_id,
        lambda session: service.update_party(
            session, principal.tenant_id, party_id, expected_version=expected, values=values,
            actor=_actor(principal, client), can_see_deleted=_privileged(principal),
        ),
    )  # fmt: skip
    _etag(response, row)
    return {"party": party_view(row)}


@router.delete("/{party_id}")
def delete_party(
    party_id: uuid.UUID,
    response: Response,
    principal: UserPrincipal = Depends(require("parties:write")),
    auth: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    row = service.transact(
        auth.engine, principal.tenant_id,
        lambda session: service.delete_party(
            session, principal.tenant_id, party_id, _actor(principal, client),
            can_see_deleted=_privileged(principal),
        ),
    )  # fmt: skip
    _etag(response, row)
    return {"party": party_view(row)}


@router.post("/{party_id}/restore")
def restore_party(
    party_id: uuid.UUID,
    response: Response,
    principal: UserPrincipal = Depends(require("parties:write")),
    auth: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    row = service.transact(
        auth.engine, principal.tenant_id,
        lambda session: service.restore_party(
            session, principal.tenant_id, party_id, _actor(principal, client),
            can_see_deleted=_privileged(principal),
        ),
    )  # fmt: skip
    _etag(response, row)
    return {"party": party_view(row)}


# --- consent ---


@router.post("/{party_id}/opt-in")
def opt_in(
    party_id: uuid.UUID,
    response: Response,
    principal: UserPrincipal = Depends(require("parties:write")),
    auth: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
    body: object = Depends(json_body),
) -> dict[str, Any]:
    source, at = schemas.parse_opt_in_body(body)
    row, _changed = service.transact(
        auth.engine, principal.tenant_id,
        lambda session: service.record_opt_in(
            session, tenant_id=principal.tenant_id, party_id=party_id, source=source, at=at,
            actor=_actor(principal, client), can_see_deleted=_privileged(principal),
        ),
    )  # fmt: skip
    _etag(response, row)
    return {"party": party_view(row)}


@router.post("/{party_id}/opt-out")
def opt_out(
    party_id: uuid.UUID,
    response: Response,
    principal: UserPrincipal = Depends(require("parties:write")),
    auth: AuthService = Depends(get_auth_service),
    client: ClientInfo = Depends(client_info),
) -> dict[str, Any]:
    row, _changed = service.transact(
        auth.engine, principal.tenant_id,
        lambda session: service.record_opt_out(
            session, tenant_id=principal.tenant_id, party_id=party_id,
            actor=_actor(principal, client), can_see_deleted=_privileged(principal),
        ),
    )  # fmt: skip
    _etag(response, row)
    return {"party": party_view(row)}
