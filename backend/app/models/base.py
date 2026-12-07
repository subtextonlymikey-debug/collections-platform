"""Shared mixins and helpers for every model."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, FetchedValue, ForeignKey, Uuid, text
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from app.db import Base
from app.models.constants import CURRENCY_REGEX

__all__ = [
    "Base",
    "SoftDeleteMixin",
    "TenantMixin",
    "TimestampMixin",
    "UUIDPrimaryKeyMixin",
    "currency_check",
    "in_list",
]


class UUIDPrimaryKeyMixin:
    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )


class TimestampMixin:
    """UTC timestamps. ``updated_at`` is refreshed by a DATABASE trigger (migration 0002), so it
    also works for raw SQL and bulk updates, not only for the ORM."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
        server_onupdate=FetchedValue(),
    )


class TenantMixin:
    @declared_attr
    def tenant_id(cls) -> Mapped[uuid.UUID]:
        return mapped_column(Uuid, ForeignKey("tenants.id"), nullable=False)


class SoftDeleteMixin:
    """Financial data is never hard-deleted: set ``deleted_at`` instead."""

    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


def in_list(column: str, values: Sequence[str], name: str) -> CheckConstraint:
    quoted = ", ".join(f"'{value}'" for value in values)
    return CheckConstraint(f"{column} IN ({quoted})", name=name)


def currency_check() -> CheckConstraint:
    return CheckConstraint(f"currency ~ '{CURRENCY_REGEX}'", name="currency_iso")
