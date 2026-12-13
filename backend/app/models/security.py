"""Rate limit counters (P5). One row per (hashed key, window).

Deliberately NOT a tenant table: no tenant_id, no row level security, keys are HMAC digests (see
app/security/ratelimit.py). UNLOGGED: fast, and emptied by a database crash (documented).
It follows the other conventions (uuid id, UTC timestamps, updated_at trigger, named constraints).
"""

from __future__ import annotations

from sqlalchemy import BigInteger, Integer, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class RateLimitCounter(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "rate_limit_counters"

    bucket_key: Mapped[str] = mapped_column(Text, nullable=False)  # hex HMAC, never a raw id
    window_start: Mapped[int] = mapped_column(BigInteger, nullable=False)  # epoch seconds
    hits: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))

    __table_args__ = (
        UniqueConstraint("bucket_key", "window_start"),
        {"prefixes": ["UNLOGGED"]},
    )
