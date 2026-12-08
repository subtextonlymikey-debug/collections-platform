from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.auth.dependencies import require_scope
from app.auth.principals import ApiKeyPrincipal

router = APIRouter(prefix="/agent", tags=["agent"])


@router.get("/whoami")
def whoami(
    principal: ApiKeyPrincipal = Depends(require_scope("agent:heartbeat")),
) -> dict[str, Any]:
    """The one route that accepts an API key in P3: lets an agent confirm its key works."""
    return {
        "key_id": principal.key_id,
        "name": principal.label,
        "scopes": sorted(principal.scopes),
        "data_source_id": principal.data_source_id,
    }
