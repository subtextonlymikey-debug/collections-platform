"""ledger tables: parties, invoices, payments, payment_allocations, credit_notes

Also installs the database backstop for "total allocated per payment never exceeds the payment
amount" (the application code checks it too, see app/ledger_guard.py).

How the backstop works: a DEFERRED constraint trigger runs at COMMIT. It first locks the payment
row with FOR NO KEY UPDATE, then sums the allocations. Two transactions allocating to the same
payment at the same time are therefore serialised: the second one waits, then sees the first
one's committed rows and fails. (NO KEY UPDATE does not conflict with the KEY SHARE lock that
foreign key checks take, so this cannot deadlock against them.)

Revision ID: 0004_ledger
Revises: 0003_identity
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_ledger"
down_revision: str | None = "0003_identity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("parties", "invoices", "payments", "payment_allocations", "credit_notes")


def _id() -> sa.Column:
    return sa.Column(
        "id", sa.Uuid(), nullable=False, server_default=sa.text("gen_random_uuid()")
    )


def _stamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("now()"),
        ),
    ]  # fmt: skip


def _tenant_id() -> sa.Column:
    return sa.Column("tenant_id", sa.Uuid(), nullable=False)


def _deleted_at() -> sa.Column:
    return sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True)


def _tenant_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id"], ["tenants.id"], name=op.f(f"fk_{table}_tenant_id_tenants")
    )


def _ref(table: str, column: str, parent: str) -> sa.ForeignKeyConstraint:
    """Tenant-safe reference: (tenant_id, <column>) -> parent (tenant_id, id)."""
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{parent}.tenant_id", f"{parent}.id"],
        name=op.f(f"fk_{table}_tenant_id_{column}_{parent}"),
    )


def _money(name: str) -> sa.Column:
    return sa.Column(name, sa.Numeric(14, 2), nullable=False)


def _currency() -> sa.Column:
    return sa.Column("currency", sa.Text(), nullable=False, server_default=sa.text("'INR'"))


def _currency_check(table: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(
        "currency ~ '^[A-Z]{3}$'", name=op.f(f"ck_{table}_currency_iso")
    )


def _touch(table: str) -> None:
    op.execute(
        f"CREATE TRIGGER trg_{table}_set_updated_at BEFORE UPDATE ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
    )


def upgrade() -> None:
    op.create_table(
        "parties",
        _id(),
        _tenant_id(),
        sa.Column("data_source_id", sa.Uuid(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("name_lower", sa.Text(), sa.Computed("lower(name)", persisted=True)),
        sa.Column("phone_e164", sa.Text(), nullable=True),
        sa.Column("email", sa.Text(), nullable=True),
        sa.Column("gstin", sa.Text(), nullable=True),
        sa.Column("credit_days", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("language", sa.Text(), nullable=False, server_default=sa.text("'en'")),
        sa.Column("whatsapp_opt_in", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("opt_in_source", sa.Text(), nullable=True),
        sa.Column("opt_in_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("do_not_remind", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "tags", postgresql.ARRAY(sa.Text()), nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        _deleted_at(),
        *_stamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_parties")),
        _tenant_fk("parties"),
        _ref("parties", "data_source_id", "data_sources"),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_parties_tenant_id_id")),
        sa.CheckConstraint(
            "phone_e164 ~ '^\\+[1-9][0-9]{7,14}$'", name=op.f("ck_parties_phone_e164_format")
        ),
        sa.CheckConstraint("language IN ('en', 'hi', 'mr')", name=op.f("ck_parties_language_valid")),
        sa.CheckConstraint("credit_days >= 0", name=op.f("ck_parties_credit_days_non_negative")),
        sa.CheckConstraint(
            "NOT whatsapp_opt_in OR (opt_in_at IS NOT NULL AND opt_in_source IS NOT NULL)",
            name=op.f("ck_parties_opt_in_has_evidence"),
        ),
    )  # fmt: skip
    op.create_index(
        op.f("uq_parties_source"),
        "parties",
        ["tenant_id", "data_source_id", "source_id"],
        unique=True,
        postgresql_where=sa.text("source_id IS NOT NULL"),
    )

    op.create_table(
        "invoices",
        _id(),
        _tenant_id(),
        sa.Column("party_id", sa.Uuid(), nullable=False),
        sa.Column("data_source_id", sa.Uuid(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=True),
        sa.Column("invoice_number", sa.Text(), nullable=False),
        sa.Column("invoice_date", sa.Date(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        _money("original_amount"),
        _money("pending_amount"),
        _currency(),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'open'")),
        sa.Column("promise_to_pay_date", sa.Date(), nullable=True),
        sa.Column("source_hash", sa.Text(), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        _deleted_at(),
        *_stamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invoices")),
        _tenant_fk("invoices"),
        _ref("invoices", "party_id", "parties"),
        _ref("invoices", "data_source_id", "data_sources"),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_invoices_tenant_id_id")),
        sa.CheckConstraint(
            "original_amount >= 0", name=op.f("ck_invoices_original_amount_non_negative")
        ),
        sa.CheckConstraint(
            "pending_amount >= 0", name=op.f("ck_invoices_pending_amount_non_negative")
        ),
        sa.CheckConstraint(
            "pending_amount <= original_amount", name=op.f("ck_invoices_pending_within_original")
        ),
        _currency_check("invoices"),
        sa.CheckConstraint(
            "status IN ('open', 'partial', 'paid', 'disputed', 'written_off', 'cancelled')",
            name=op.f("ck_invoices_status_valid"),
        ),
    )
    op.create_index(
        op.f("uq_invoices_source"),
        "invoices",
        ["tenant_id", "data_source_id", "source_id"],
        unique=True,
        postgresql_where=sa.text("source_id IS NOT NULL"),
    )

    op.create_table(
        "payments",
        _id(),
        _tenant_id(),
        sa.Column("party_id", sa.Uuid(), nullable=False),
        _money("amount"),
        _currency(),
        sa.Column("method", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("data_source_id", sa.Uuid(), nullable=True),
        sa.Column("external_id", sa.Text(), nullable=True),
        sa.Column("reference", sa.Text(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        *_stamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payments")),
        _tenant_fk("payments"),
        _ref("payments", "party_id", "parties"),
        _ref("payments", "data_source_id", "data_sources"),
        _ref("payments", "created_by", "users"),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_payments_tenant_id_id")),
        sa.CheckConstraint("amount > 0", name=op.f("ck_payments_amount_positive")),
        _currency_check("payments"),
        sa.CheckConstraint(
            "method IN ('upi', 'bank', 'cash', 'cheque', 'other')",
            name=op.f("ck_payments_method_valid"),
        ),
        sa.CheckConstraint(
            "source IN ('razorpay', 'manual', 'import', 'tally_sync')",
            name=op.f("ck_payments_source_valid"),
        ),
    )
    op.create_index(
        op.f("uq_payments_external"),
        "payments",
        ["tenant_id", "source", "external_id"],
        unique=True,
        postgresql_where=sa.text("external_id IS NOT NULL"),
    )

    op.create_table(
        "payment_allocations",
        _id(),
        _tenant_id(),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        _money("amount"),
        *_stamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payment_allocations")),
        _tenant_fk("payment_allocations"),
        _ref("payment_allocations", "payment_id", "payments"),
        _ref("payment_allocations", "invoice_id", "invoices"),
        sa.UniqueConstraint(
            "tenant_id", "payment_id", "invoice_id",
            name=op.f("uq_payment_allocations_tenant_id_payment_id_invoice_id"),
        ),
        sa.CheckConstraint("amount > 0", name=op.f("ck_payment_allocations_amount_positive")),
    )  # fmt: skip

    op.create_table(
        "credit_notes",
        _id(),
        _tenant_id(),
        sa.Column("party_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=True),
        sa.Column("data_source_id", sa.Uuid(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=True),
        sa.Column("number", sa.Text(), nullable=False),
        _money("amount"),
        _currency(),
        sa.Column("issued_on", sa.Date(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("source_hash", sa.Text(), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        _deleted_at(),
        *_stamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_credit_notes")),
        _tenant_fk("credit_notes"),
        _ref("credit_notes", "party_id", "parties"),
        _ref("credit_notes", "invoice_id", "invoices"),
        _ref("credit_notes", "data_source_id", "data_sources"),
        sa.CheckConstraint("amount >= 0", name=op.f("ck_credit_notes_amount_non_negative")),
        _currency_check("credit_notes"),
    )
    op.create_index(
        op.f("uq_credit_notes_source"),
        "credit_notes",
        ["tenant_id", "data_source_id", "source_id"],
        unique=True,
        postgresql_where=sa.text("source_id IS NOT NULL"),
    )

    for table in TABLES:
        _touch(table)

    # --- allocation backstop (see module docstring) -----------------------------------------
    op.execute(
        """
        CREATE OR REPLACE FUNCTION enforce_allocation_total() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            cap numeric;
            total numeric;
        BEGIN
            SELECT amount INTO cap FROM payments WHERE id = NEW.payment_id FOR NO KEY UPDATE;
            SELECT COALESCE(SUM(amount), 0) INTO total
              FROM payment_allocations WHERE payment_id = NEW.payment_id;
            IF total > cap THEN
                RAISE EXCEPTION 'allocations (%) exceed payment amount (%)', total, cap
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NULL;
        END
        $$
        """
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER trg_payment_allocations_total "
        "AFTER INSERT OR UPDATE ON payment_allocations "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION enforce_allocation_total()"
    )
    # Lowering a payment's amount below what is already allocated is rejected too.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION enforce_payment_covers_allocations() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            total numeric;
        BEGIN
            SELECT COALESCE(SUM(amount), 0) INTO total
              FROM payment_allocations WHERE payment_id = NEW.id;
            IF total > NEW.amount THEN
                RAISE EXCEPTION 'payment amount (%) is below its allocations (%)', NEW.amount, total
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER trg_payments_cover_allocations BEFORE UPDATE OF amount ON payments "
        "FOR EACH ROW EXECUTE FUNCTION enforce_payment_covers_allocations()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_payments_cover_allocations ON payments")
    op.execute("DROP FUNCTION IF EXISTS enforce_payment_covers_allocations()")
    op.execute("DROP TRIGGER IF EXISTS trg_payment_allocations_total ON payment_allocations")
    op.execute("DROP FUNCTION IF EXISTS enforce_allocation_total()")
    op.drop_index(op.f("uq_credit_notes_source"), table_name="credit_notes")
    op.drop_table("credit_notes")
    op.drop_table("payment_allocations")
    op.drop_index(op.f("uq_payments_external"), table_name="payments")
    op.drop_table("payments")
    op.drop_index(op.f("uq_invoices_source"), table_name="invoices")
    op.drop_table("invoices")
    op.drop_index(op.f("uq_parties_source"), table_name="parties")
    op.drop_table("parties")
