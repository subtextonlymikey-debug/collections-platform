"""parties, invoices, payments, payment_allocations, credit_notes.

Every reference between tenant tables is a COMPOSITE foreign key (tenant_id, x_id), so a row can
never point at another tenant's row, even by mistake. (Foreign key checks run outside row level
security, so RLS alone would not stop that.) Money is NUMERIC(14,2) / Decimal, never float.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import (
    Base,
    SoftDeleteMixin,
    TenantMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    currency_check,
    in_list,
)
from app.models.constants import (
    E164_REGEX,
    INVOICE_STATUSES,
    LANGUAGES,
    PAYMENT_METHODS,
    PAYMENT_SOURCES,
)
from app.models.types import Money

_SOURCE_PREDICATE = text("source_id IS NOT NULL")


class Party(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, SoftDeleteMixin, Base):
    """A customer / debtor."""

    __tablename__ = "parties"

    data_source_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_id: Mapped[str | None] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    # lower(name), kept by PostgreSQL itself. Searching a plain stored column lets the index be used
    # under row level security, which lower(name) written in the query cannot (not leakproof).
    name_lower: Mapped[str | None] = mapped_column(Text, Computed("lower(name)", persisted=True))
    phone_e164: Mapped[str | None] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(Text)
    gstin: Mapped[str | None] = mapped_column(Text)
    credit_days: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    language: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'en'"))
    whatsapp_opt_in: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    opt_in_source: Mapped[str | None] = mapped_column(Text)
    opt_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    do_not_remind: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    notes: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    source_hash: Mapped[str | None] = mapped_column(Text)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    missing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "data_source_id"], ["data_sources.tenant_id", "data_sources.id"]
        ),
        UniqueConstraint("tenant_id", "id"),
        CheckConstraint(f"phone_e164 ~ '{E164_REGEX}'", name="phone_e164_format"),
        in_list("language", LANGUAGES, "language_valid"),
        CheckConstraint("credit_days >= 0", name="credit_days_non_negative"),
        CheckConstraint(
            "NOT whatsapp_opt_in OR (opt_in_at IS NOT NULL AND opt_in_source IS NOT NULL)",
            name="opt_in_has_evidence",
        ),
        # The same record imported twice must never create a second row.
        Index(
            "uq_parties_source",
            "tenant_id",
            "data_source_id",
            "source_id",
            unique=True,
            postgresql_where=_SOURCE_PREDICATE,
        ),
        Index("ix_parties_tenant_name_lower", "tenant_id", "name_lower"),
        Index("ix_parties_tenant_phone_e164", "tenant_id", "phone_e164"),
    )


class Invoice(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "invoices"

    party_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    data_source_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_id: Mapped[str | None] = mapped_column(Text)
    invoice_number: Mapped[str] = mapped_column(Text, nullable=False)
    invoice_date: Mapped[date] = mapped_column(Date, nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    original_amount: Mapped[Decimal] = mapped_column(Money, nullable=False)
    pending_amount: Mapped[Decimal] = mapped_column(Money, nullable=False)
    currency: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'INR'"))
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'open'"))
    promise_to_pay_date: Mapped[date | None] = mapped_column(Date)
    source_hash: Mapped[str | None] = mapped_column(Text)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    missing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "party_id"], ["parties.tenant_id", "parties.id"]),
        ForeignKeyConstraint(
            ["tenant_id", "data_source_id"], ["data_sources.tenant_id", "data_sources.id"]
        ),
        UniqueConstraint("tenant_id", "id"),
        CheckConstraint("original_amount >= 0", name="original_amount_non_negative"),
        CheckConstraint("pending_amount >= 0", name="pending_amount_non_negative"),
        CheckConstraint("pending_amount <= original_amount", name="pending_within_original"),
        currency_check(),
        in_list("status", INVOICE_STATUSES, "status_valid"),
        Index(
            "uq_invoices_source",
            "tenant_id",
            "data_source_id",
            "source_id",
            unique=True,
            postgresql_where=_SOURCE_PREDICATE,
        ),
        Index("ix_invoices_tenant_status_due_date", "tenant_id", "status", "due_date"),
        Index("ix_invoices_tenant_party_id", "tenant_id", "party_id"),
        Index(
            "ix_invoices_tenant_due_date_unpaid",
            "tenant_id",
            "due_date",
            postgresql_where=text("status IN ('open', 'partial')"),
        ),
    )


class Payment(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "payments"

    party_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Money, nullable=False)
    currency: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'INR'"))
    method: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    data_source_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    external_id: Mapped[str | None] = mapped_column(Text)
    reference: Mapped[str | None] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    notes: Mapped[str | None] = mapped_column(Text)
    source_id: Mapped[str | None] = mapped_column(Text)
    source_hash: Mapped[str | None] = mapped_column(Text)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    missing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "party_id"], ["parties.tenant_id", "parties.id"]),
        ForeignKeyConstraint(
            ["tenant_id", "data_source_id"], ["data_sources.tenant_id", "data_sources.id"]
        ),
        ForeignKeyConstraint(["tenant_id", "created_by"], ["users.tenant_id", "users.id"]),
        UniqueConstraint("tenant_id", "id"),
        CheckConstraint("amount > 0", name="amount_positive"),
        currency_check(),
        in_list("method", PAYMENT_METHODS, "method_valid"),
        in_list("source", PAYMENT_SOURCES, "source_valid"),
        # A gateway or import row delivered twice must not become two payments.
        Index(
            "uq_payments_external",
            "tenant_id",
            "source",
            "external_id",
            unique=True,
            postgresql_where=text("external_id IS NOT NULL"),
        ),
        Index(
            "uq_payments_source",
            "tenant_id",
            "data_source_id",
            "source_id",
            unique=True,
            postgresql_where=_SOURCE_PREDICATE,
        ),
        Index("ix_payments_tenant_received_at", "tenant_id", "received_at"),
        Index("ix_payments_tenant_party_id", "tenant_id", "party_id"),
    )


class PaymentAllocation(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    """Part of a payment applied to an invoice. The total allocated per payment can never exceed
    the payment amount: enforced in code (app/ledger_guard.py) AND by a deferred constraint trigger
    in the database (migration 0004)."""

    __tablename__ = "payment_allocations"

    payment_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    invoice_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Money, nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "payment_id"], ["payments.tenant_id", "payments.id"]),
        ForeignKeyConstraint(["tenant_id", "invoice_id"], ["invoices.tenant_id", "invoices.id"]),
        UniqueConstraint("tenant_id", "payment_id", "invoice_id"),
        CheckConstraint("amount > 0", name="amount_positive"),
        Index("ix_payment_allocations_tenant_invoice_id", "tenant_id", "invoice_id"),
    )


class CreditNote(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "credit_notes"

    party_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    data_source_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_id: Mapped[str | None] = mapped_column(Text)
    number: Mapped[str] = mapped_column(Text, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Money, nullable=False)
    currency: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'INR'"))
    issued_on: Mapped[date] = mapped_column(Date, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    source_hash: Mapped[str | None] = mapped_column(Text)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    missing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "party_id"], ["parties.tenant_id", "parties.id"]),
        ForeignKeyConstraint(["tenant_id", "invoice_id"], ["invoices.tenant_id", "invoices.id"]),
        ForeignKeyConstraint(
            ["tenant_id", "data_source_id"], ["data_sources.tenant_id", "data_sources.id"]
        ),
        CheckConstraint("amount >= 0", name="amount_non_negative"),
        currency_check(),
        Index(
            "uq_credit_notes_source",
            "tenant_id",
            "data_source_id",
            "source_id",
            unique=True,
            postgresql_where=_SOURCE_PREDICATE,
        ),
        Index("ix_credit_notes_tenant_party_id", "tenant_id", "party_id"),
        Index("ix_credit_notes_tenant_invoice_id", "tenant_id", "invoice_id"),
    )
