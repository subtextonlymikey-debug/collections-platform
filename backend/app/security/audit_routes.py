"""GET /audit. The permission check is injected: wiring passes P3's ``require("audit:read")``.
Nothing here imports P3."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.engine import Engine

from app.db import tenant_session
from app.security.audit import list_events
from app.security.audit_query import AuditQueryError, parse_audit_query
from app.security.errors import SecurityError
from app.security.identity import Identity


def create_audit_router(
    identity_dependency: Callable[..., Identity],
    engine: Engine | None = None,
    *,
    engine_for: Callable[[Request], Engine | None] | None = None,
) -> APIRouter:
    """``engine`` is used as is (tests); ``engine_for`` is a function of the request that returns
    it (the app passes P3's, so an engine injected into ``create_app`` is the one used)."""
    router = APIRouter(tags=["audit"])

    @router.get("/audit")
    def read_audit(
        request: Request,
        response: Response,
        identity: Identity = Depends(identity_dependency),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"  # an audit trail is never cached
        try:
            query = parse_audit_query(request.query_params.multi_items())
        except AuditQueryError as error:
            message = f"{error.field}: {error.message}"
            raise SecurityError(422, "validation_error", message) from None
        used = engine_for(request) if engine_for else engine
        with tenant_session(identity.tenant_id, engine=used) as session:
            items, next_cursor = list_events(session, identity.tenant_id, query)
        return {"items": items, "next_cursor": next_cursor}

    return router
