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
def ready() -> dict[str, str]:
    """Readiness: dependencies (PostgreSQL) are reachable."""
    try:
        check_database()
    except Exception:
        logger.exception("readiness check failed: database unreachable")
        raise HTTPException(
            status_code=503, detail={"status": "unavailable", "database": "down"}
        ) from None
    return {"status": "ok", "database": "ok"}
