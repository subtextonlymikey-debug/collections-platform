"""Who/where of a request, for the audit trail. PURE: takes plain values, not a web request."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from app.security.client_ip import resolve_client_ip

MAX_USER_AGENT = 512


@dataclass(frozen=True)
class AuditContext:
    request_id: str | None = None
    ip: str | None = None
    user_agent: str | None = None


def clean_user_agent(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = "".join(ch for ch in value if unicodedata.category(ch) != "Cc").strip()
    return cleaned[:MAX_USER_AGENT] or None


def build_audit_context(
    *,
    peer: str | None,
    forwarded_for: str | None,
    user_agent: str | None,
    request_id: str | None,
    trusted_hops: int,
) -> AuditContext:
    """The address comes from ``resolve_client_ip``: a client-supplied X-Forwarded-For prefix
    can never choose what is written to the audit log."""
    return AuditContext(
        request_id=request_id,
        ip=resolve_client_ip(peer, forwarded_for, trusted_hops),
        user_agent=clean_user_agent(user_agent),
    )
