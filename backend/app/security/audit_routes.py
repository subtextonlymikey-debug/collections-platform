"""GET /audit. The permission check is injected: wiring passes P3's ``require("audit:read")``.
Nothing here imports P3."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.engine import Engine

from app.db import tenant_session
from app.security.audit import list_events
from app.security.audit_query import AuditQueryError, parse_audit_query
from app.security.errors import SecurityError
from app.security.identity import Identity


def create_audit_router(
    identity_dependency: Callable[..., Identity],
    engine_for: Callable[[Request], Engine | None] | Engine | None = None,
) -> APIRouter:
    """``engine_for`` is the engine itself (tests), or a function of the request that returns it
    (the app passes P3's, so tests that inject an engine into ``create_app`` work)."""
    router = APIRouter(tags=["audit"])

    @router.get("/audit")
    def read_audit(
        request: Request, identity: Identity = Depends(identity_dependency)
    ) -> dict[str, Any]:
        try:
            query = parse_audit_query(request.query_params.multi_items())
        except AuditQueryError as error:
            message = f"{error.field}: {error.message}"
            raise SecurityError(422, "validation_error", message) from None
        engine = engine_for(request) if callable(engine_for) else engine_for
        with tenant_session(identity.tenant_id, engine=engine) as session:
            items, next_cursor = list_events(session, identity.tenant_id, query)
        return {"items": items, "next_cursor": next_cursor}

    return router
