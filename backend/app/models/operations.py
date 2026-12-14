"""sync_runs, webhook_events, audit_log."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantMixin, TimestampMixin, UUIDPrimaryKeyMixin, in_list
from app.models.constants import SYNC_STATUSES, WEBHOOK_SOURCES


class SyncRun(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "sync_runs"

    data_source_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'running'"))
    records_received: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    records_changed: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    error: Mapped[str | None] = mapped_column(Text)
    batch_id: Mapped[str | None] = mapped_column(Text)
    snapshot: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    updated_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    unchanged_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    rejected_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    result: Mapped[dict | None] = mapped_column(JSONB)
    raw_payload: Mapped[dict | None] = mapped_column(JSONB)

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "data_source_id"], ["data_sources.tenant_id", "data_sources.id"]
        ),
        in_list("status", SYNC_STATUSES, "status_valid"),
        CheckConstraint("records_received >= 0", name="records_received_non_negative"),
        CheckConstraint("records_changed >= 0", name="records_changed_non_negative"),
        CheckConstraint("created_count >= 0", name="created_count_non_negative"),
        CheckConstraint("updated_count >= 0", name="updated_count_non_negative"),
        CheckConstraint("unchanged_count >= 0", name="unchanged_count_non_negative"),
        CheckConstraint("rejected_count >= 0", name="rejected_count_non_negative"),
        Index(
            "uq_sync_runs_batch",
            "tenant_id",
            "data_source_id",
            "batch_id",
            unique=True,
            postgresql_where=text("batch_id IS NOT NULL"),
        ),
        CheckConstraint(
            "finished_at IS NULL OR finished_at >= started_at", name="finished_after_started"
        ),
    )


# Newest runs first for one data source. Defined after the class so it can use .desc().
Index(
    "ix_sync_runs_tenant_data_source_id_started_at",
    SyncRun.tenant_id,
    SyncRun.data_source_id,
    SyncRun.started_at.desc(),
)


class WebhookEvent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Raw inbound webhooks. tenant_id stays NULL until the event is matched to a tenant, so
    this table has no row level security; the runtime role may only insert, read, and fill in
    tenant_id / processed_at / error (see migration 0006)."""

    __tablename__ = "webhook_events"

    source: Mapped[str] = mapped_column(Text, nullable=False)
    event_id: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("tenants.id"))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        # The same webhook delivered twice can never be processed twice.
        UniqueConstraint("source", "event_id"),
        in_list("source", WEBHOOK_SOURCES, "source_valid"),
        Index(
            "ix_webhook_events_received_at_unprocessed",
            "received_at",
            postgresql_where=text("processed_at IS NULL"),
        ),
    )


class AuditLog(UUIDPrimaryKeyMixin, TenantMixin, Base):
    """Append-only. The runtime role has INSERT and SELECT only (no UPDATE, DELETE, TRUNCATE)."""

    __tablename__ = "audit_log"

    user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    entity: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    ip: Mapped[str | None] = mapped_column(INET)
    request_id: Mapped[str | None] = mapped_column(Text)
    user_agent: Mapped[str | None] = mapped_column(Text)  # truncated to 512 characters by the code
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "user_id"], ["users.tenant_id", "users.id"]),
        Index("ix_audit_log_tenant_created_at", "tenant_id", "created_at"),
        Index("ix_audit_log_tenant_entity_entity_id", "tenant_id", "entity", "entity_id"),
    )


# GET /audit: newest first with keyset pagination on (created_at, id).
Index(
    "ix_audit_log_tenant_created_at_id",
    AuditLog.tenant_id,
    AuditLog.created_at.desc(),
    AuditLog.id.desc(),
)
