"""P3 database objects, declared on the shared metadata WITHOUT editing any P2 file.

* ``refresh_tokens`` is a new table.
* The new ``users`` / ``api_keys`` columns and the ``key_prefix`` unique index are added to the
  existing P2 ``Table`` objects here, so ``alembic check`` sees the same schema the P3 migrations
  create. The P2 ORM classes (``User``, ``ApiKey``) do not map these columns on purpose: P3 reads
  and writes them with Core statements on ``USERS`` / ``API_KEYS``, and the database defaults
  apply when P2 code inserts rows.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Table,
    Text,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.base import TenantMixin, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.identity import ApiKey, User

USERS: Table = User.__table__  # type: ignore[assignment]
API_KEYS: Table = ApiKey.__table__  # type: ignore[assignment]


def _add_columns(table: Table, *columns: Column) -> None:
    for column in columns:
        if column.name not in table.c:  # importing twice must not duplicate
            table.append_column(column)


_add_columns(
    USERS,
    Column("failed_login_count", Integer, nullable=False, server_default=text("0")),
    Column("locked_until", DateTime(timezone=True)),
    Column("password_changed_at", DateTime(timezone=True)),
    Column("token_version", Integer, nullable=False, server_default=text("0")),
    Column("must_change_password", Boolean, nullable=False, server_default=text("false")),
)
_add_columns(API_KEYS, Column("expires_at", DateTime(timezone=True)))

if "uq_api_keys_key_prefix" not in {index.name for index in API_KEYS.indexes}:
    Index("uq_api_keys_key_prefix", API_KEYS.c.key_prefix, unique=True)


class RefreshToken(UUIDPrimaryKeyMixin, TimestampMixin, TenantMixin, Base):
    """Only the SHA-256 hash of the token is stored. Each use retires the row (``rotated_at``)
    and creates the next one in the same family; presenting a retired token revokes the family."""

    __tablename__ = "refresh_tokens"

    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    family_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    token_hash: Mapped[str] = mapped_column(Text, nullable=False)
    session_started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    ip: Mapped[str | None] = mapped_column(Text)
    user_agent: Mapped[str | None] = mapped_column(Text)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "user_id"], ["users.tenant_id", "users.id"]),
        CheckConstraint("char_length(token_hash) = 64", name="token_hash_is_sha256_hex"),
        Index("uq_refresh_tokens_token_hash", "token_hash", unique=True),
        Index("ix_refresh_tokens_tenant_user", "tenant_id", "user_id"),
        Index("ix_refresh_tokens_tenant_family", "tenant_id", "family_id"),
    )
