"""The audit recorder and reader (database).

``record_audit`` is called INSIDE the transaction that makes the change, with the same session:

    with tenant_session(tenant_id) as session:
        session.execute(update(...))                 # the change
        record_audit(session, identity=..., ...)     # the event, same transaction
    # commit: both are saved.  Any exception before this point: both are rolled back.

So a failed change leaves no event, and a successful change never lacks one: there is no way to
commit one without the other, because they are one transaction. If recording itself fails (bad
data, database error) the exception propagates and the change is rolled back too: it FAILS CLOSED.

Redaction happens at WRITE time: keys such as password, token, secret, key_hash and logo are
replaced, bytes are never stored (only their size), and an oversized payload is replaced by a
marker. LIMIT: audit rows are append-only for the runtime role (no UPDATE or DELETE grant) but the
database owner and superusers can still alter them; that is a deployment control, not this code.
"""

from __future__ import annotations

import ipaddress
import json
import re
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.models import AuditLog
from app.security.audit_query import AuditQuery, encode_cursor
from app.security.context import AuditContext, clean_user_agent
from app.security.identity import Identity
from app.security.redaction import redact_value

MAX_PAYLOAD_BYTES = 64 * 1024
_LABEL = re.compile(r"[A-Za-z0-9_.:-]{1,100}")


def prepare_payload(value: Any) -> Any:
    """Redact, then replace a payload that is too big by a marker (never store a huge blob)."""
    if value is None:
        return None
    cleaned = redact_value(value)
    size = len(json.dumps(cleaned, default=str))
    if size > MAX_PAYLOAD_BYTES:
        return {"truncated": True, "size": size}
    return cleaned


def _valid_ip(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


def add_audit_event(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    action: str,
    entity: str,
    entity_id: uuid.UUID | None = None,
    before: Any = None,
    after: Any = None,
    ip: str | None = None,
    user_agent: str | None = None,
    request_id: str | None = None,
    flush: bool = False,
) -> None:
    """The ONE place an audit row is built (P3's ``record_event`` and ``record_audit`` both call
    it): label check, redaction, valid IP or NULL, capped user agent and request id."""
    if not _LABEL.fullmatch(action) or not _LABEL.fullmatch(entity):
        # A programming error, not user input: fail loudly in development and tests.
        raise ValueError("audit action and entity must match [A-Za-z0-9_.:-]{1,100}")
    session.add(
        AuditLog(
            tenant_id=tenant_id,
            user_id=user_id,
            action=action,
            entity=entity,
            entity_id=entity_id,
            before=prepare_payload(before),
            after=prepare_payload(after),
            ip=_valid_ip(ip),
            request_id=request_id[:100] if request_id else None,
            user_agent=clean_user_agent(user_agent),
        )
    )
    if flush:
        session.flush()  # surface any problem now, inside the change's transaction


def record_audit(
    session: Session,
    *,
    identity: Identity,
    action: str,
    entity: str,
    entity_id: uuid.UUID | None = None,
    before: Any = None,
    after: Any = None,
    context: AuditContext | None = None,
) -> None:
    """Add one audit event to ``session`` (flushed now, committed with the caller's change)."""
    context = context or AuditContext()
    add_audit_event(
        session,
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        action=action,
        entity=entity,
        entity_id=entity_id,
        before=before,
        after=after,
        ip=context.ip,
        user_agent=context.user_agent,
        request_id=context.request_id,
        flush=True,
    )


def event_view(row: AuditLog) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "created_at": row.created_at.isoformat(),
        "user_id": str(row.user_id) if row.user_id else None,
        "action": row.action,
        "entity": row.entity,
        "entity_id": str(row.entity_id) if row.entity_id else None,
        "before": row.before,
        "after": row.after,
        "request_id": row.request_id,
        "ip": str(row.ip) if row.ip else None,
        "user_agent": row.user_agent,
    }


def build_events_statement(tenant_id: uuid.UUID, query: AuditQuery):  # noqa: ANN201
    """The SELECT behind GET /audit (separate so the query plan can be tested).
    The explicit tenant filter repeats what row level security already guarantees."""
    statement = select(AuditLog).where(AuditLog.tenant_id == tenant_id)
    if query.action:
        statement = statement.where(AuditLog.action == query.action)
    if query.entity:
        statement = statement.where(AuditLog.entity == query.entity)
    if query.user_id:
        statement = statement.where(AuditLog.user_id == query.user_id)
    if query.since:
        statement = statement.where(AuditLog.created_at >= query.since)
    if query.until:
        statement = statement.where(AuditLog.created_at <= query.until)
    if query.cursor:
        statement = statement.where(
            tuple_(AuditLog.created_at, AuditLog.id) < tuple_(query.cursor[0], query.cursor[1])
        )
    return statement.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(query.limit + 1)


def list_events(
    session: Session, tenant_id: uuid.UUID, query: AuditQuery
) -> tuple[list[dict[str, Any]], str | None]:
    """One page of events, newest first, plus the cursor for the next page (None at the end)."""
    rows = session.execute(build_events_statement(tenant_id, query)).scalars().all()
    page = rows[: query.limit]
    has_more = len(rows) > query.limit and bool(page)
    next_cursor = encode_cursor(page[-1].created_at, page[-1].id) if has_more else None
    return [event_view(row) for row in page], next_cursor
