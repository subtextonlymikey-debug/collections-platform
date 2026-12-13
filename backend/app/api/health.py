from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request

from app.db import check_database

router = APIRouter(tags=["health"])
logger = logging.getLogger(__name__)


@router.get("/health")
def health(request: Request) -> dict[str, str]:
    """Liveness: the process is up and configuration loaded. Never touches the database."""
    settings = request.app.state.settings
    return {
        "status": "ok",
        "service": settings.service_name,
        "environment": settings.environment,
        "version": settings.release_version,
    }


@router.get("/health/ready")
def ready(request: Request) -> dict[str, object]:
    """Readiness: dependencies (PostgreSQL) are reachable. When the startup tenant isolation
    check ran, its result is included (booleans and counts only, never table or role names)."""
    try:
        check_database()
    except Exception:
        logger.exception("readiness check failed: database unreachable")
        raise HTTPException(
            status_code=503, detail={"status": "unavailable", "database": "down"}
        ) from None
    body: dict[str, object] = {"status": "ok", "database": "ok"}
    report = getattr(request.app.state, "isolation_report", None)
    if report is not None:
        body["tenant_isolation"] = report.public()
    return body
