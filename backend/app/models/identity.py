"""tenants, users, data_sources, api_keys."""

from __future__ import annotations

import uuid
from datetime import datetime, time

from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Text,
    Time,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantMixin, TimestampMixin, UUIDPrimaryKeyMixin, in_list
from app.models.constants import (
    AGENT_STATUSES,
    DATA_SOURCE_KINDS,
    DATA_SOURCE_STATUSES,
    SECRET_CONFIG_KEYS,
    TENANT_STATUSES,
    USER_ROLES,
)


class Tenant(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One customer business. Has no tenant_id (it IS the tenant) and no row level security."""

    __tablename__ = "tenants"

    name: Mapped[str] = mapped_column(Text, nullable=False)
    slug: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'active'"))
    plan: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'trial'"))
    timezone: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'Asia/Kolkata'")
    )
    send_window_start: Mapped[time] = mapped_column(
        Time, nullable=False, server_default=text("'09:00'")
    )
    send_window_end: Mapped[time] = mapped_column(
        Time, nullable=False, server_default=text("'19:00'")
    )

    __table_args__ = (
        UniqueConstraint("slug"),
        in_list("status", TENANT_STATUSES, "status_valid"),
        CheckConstraint("slug ~ '^[a-z0-9][a-z0-9-]{1,62}$'", name="slug_format"),
        CheckConstraint("send_window_start < send_window_end", name="send_window_order"),
    )


class User(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    """Email is unique per tenant. Whether it must also be unique ACROSS tenants (for login)
    is decided in P3: see docs/database.md."""

    __tablename__ = "users"

    name: Mapped[str] = mapped_column(Text, nullable=False)
    email: Mapped[str] = mapped_column(Text, nullable=False)
    password_hash: Mapped[str | None] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),  # target of tenant-safe foreign keys
        in_list("role", USER_ROLES, "role_valid"),
        Index("uq_users_tenant_lower_email", "tenant_id", text("lower(email)"), unique=True),
    )


class DataSource(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "data_sources"

    kind: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'active'"))
    # Never store secrets here (a CHECK rejects the obvious key names).
    config: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    agent_version: Mapped[str | None] = mapped_column(Text)
    agent_status: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        in_list("kind", DATA_SOURCE_KINDS, "kind_valid"),
        in_list("status", DATA_SOURCE_STATUSES, "status_valid"),
        CheckConstraint(
            "agent_status IS NULL OR agent_status IN ("
            + ", ".join(f"'{v}'" for v in AGENT_STATUSES)
            + ")",
            name="agent_status_valid",
        ),
        CheckConstraint("jsonb_typeof(config) = 'object'", name="config_is_object"),
        CheckConstraint(
            "NOT (config ?| ARRAY[" + ", ".join(f"'{k}'" for k in SECRET_CONFIG_KEYS) + "])",
            name="config_no_secret_keys",
        ),
    )


class ApiKey(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    """Only a hash of the key is stored, never the key itself."""

    __tablename__ = "api_keys"

    data_source_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    key_prefix: Mapped[str] = mapped_column(Text, nullable=False)
    key_hash: Mapped[str] = mapped_column(Text, nullable=False)
    scopes: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "data_source_id"], ["data_sources.tenant_id", "data_sources.id"]
        ),
        # Prefixes are globally unique so a key can be found before the tenant is known (P3).
        UniqueConstraint("key_prefix"),
    )
