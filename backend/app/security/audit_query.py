"""GET /audit query parsing and cursors. PURE (no database, no web framework).

Strict: unknown or repeated parameters are refused, every value is validated, nothing is echoed
back in an error. Pagination is keyset on (created_at, id), newest first; the cursor is the
position of the last row returned.
"""

from __future__ import annotations

import base64
import json
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

ALLOWED_PARAMS = frozenset({"action", "entity", "user", "since", "until", "cursor", "limit"})
DEFAULT_LIMIT = 50
MAX_LIMIT = 200

_LABEL = re.compile(r"[A-Za-z0-9_.:-]{1,100}")
_INSTANT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?"
    r"(?:Z|[+-][0-9]{2}:[0-9]{2})"
)
_CURSOR = re.compile(r"[A-Za-z0-9_-]{1,200}")


class AuditQueryError(ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


@dataclass(frozen=True)
class AuditQuery:
    action: str | None = None
    entity: str | None = None
    user_id: uuid.UUID | None = None
    since: datetime | None = None
    until: datetime | None = None
    cursor: tuple[datetime, uuid.UUID] | None = None
    limit: int = DEFAULT_LIMIT


def parse_instant(value: str, field: str) -> datetime:
    """Strict ISO 8601 with a UTC offset (a time with no offset would be a guess)."""
    if not _INSTANT.fullmatch(value):
        raise AuditQueryError(field, "must be a time with an offset, like 2026-12-07T03:30:00Z")
    try:
        return datetime.fromisoformat(value).astimezone(UTC)
    except ValueError:
        raise AuditQueryError(field, "is not a real date and time") from None


def encode_cursor(created_at: datetime, event_id: uuid.UUID) -> str:
    raw = json.dumps([created_at.astimezone(UTC).isoformat(), str(event_id)]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(value: str) -> tuple[datetime, uuid.UUID]:
    if not _CURSOR.fullmatch(value):
        raise AuditQueryError("cursor", "is not valid")
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        stamp, identifier = json.loads(raw)
        if not isinstance(stamp, str) or not isinstance(identifier, str):
            raise TypeError
        moment = datetime.fromisoformat(stamp)
        if moment.tzinfo is None:
            raise ValueError
        return moment.astimezone(UTC), uuid.UUID(identifier)
    except (ValueError, TypeError, UnicodeDecodeError):
        raise AuditQueryError("cursor", "is not valid") from None


def parse_audit_query(pairs: Iterable[tuple[str, str]]) -> AuditQuery:
    params: dict[str, str] = {}
    for key, value in pairs:
        if key not in ALLOWED_PARAMS:
            raise AuditQueryError(key[:50], "is not an accepted parameter")
        if key in params:
            raise AuditQueryError(key, "may only be given once")
        params[key] = value

    for name in ("action", "entity"):
        if name in params and not _LABEL.fullmatch(params[name]):
            raise AuditQueryError(name, "may use letters, digits and _ . : - (up to 100)")
    user_id = None
    if "user" in params:
        try:
            user_id = uuid.UUID(params["user"])
        except ValueError:
            raise AuditQueryError("user", "must be a user id") from None
    since = parse_instant(params["since"], "since") if "since" in params else None
    until = parse_instant(params["until"], "until") if "until" in params else None
    if since and until and since > until:
        raise AuditQueryError("since", "must not be after until")
    limit = DEFAULT_LIMIT
    if "limit" in params:
        text = params["limit"]
        if not re.fullmatch(r"[0-9]{1,4}", text) or not 1 <= int(text) <= MAX_LIMIT:
            raise AuditQueryError("limit", f"must be a whole number from 1 to {MAX_LIMIT}")
        limit = int(text)
    cursor = decode_cursor(params["cursor"]) if "cursor" in params else None
    return AuditQuery(
        action=params.get("action"), entity=params.get("entity"), user_id=user_id,
        since=since, until=until, cursor=cursor, limit=limit,
    )  # fmt: skip
