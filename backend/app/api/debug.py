from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/debug", tags=["debug"])


@router.get("/sentry-error")
def sentry_error() -> None:
    """Raise on purpose to confirm errors reach Sentry. Only mounted when ENVIRONMENT=local."""
    raise RuntimeError("Sentry connectivity test: this error is intentional")
