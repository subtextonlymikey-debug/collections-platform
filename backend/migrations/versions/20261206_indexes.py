"""performance indexes

Every index on a tenant table starts with tenant_id (so one tenant's query never scans another
tenant's rows). Integrity indexes (unique rules) were created with their tables; this migration
holds the plain performance ones. Why each exists: docs/database.md.

Revision ID: 0007_indexes
Revises: 0006_rls_roles
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_indexes"
down_revision: str | None = "0006_rls_roles"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (index name, table, columns/expressions, postgresql_where)
INDEXES: list[tuple[str, str, list, str | None]] = [
    ("ix_parties_tenant_lower_name", "parties", ["tenant_id", sa.text("lower(name)")], None),
    ("ix_parties_tenant_phone_e164", "parties", ["tenant_id", "phone_e164"], None),
    ("ix_invoices_tenant_status_due_date", "invoices", ["tenant_id", "status", "due_date"], None),
    ("ix_invoices_tenant_party_id", "invoices", ["tenant_id", "party_id"], None),
    (
        "ix_invoices_tenant_due_date_unpaid",
        "invoices",
        ["tenant_id", "due_date"],
        "status IN ('open', 'partial')",
    ),
    ("ix_payments_tenant_received_at", "payments", ["tenant_id", "received_at"], None),
    ("ix_payments_tenant_party_id", "payments", ["tenant_id", "party_id"], None),
    (
        "ix_payment_allocations_tenant_invoice_id",
        "payment_allocations",
        ["tenant_id", "invoice_id"],
        None,
    ),
    ("ix_credit_notes_tenant_party_id", "credit_notes", ["tenant_id", "party_id"], None),
    ("ix_credit_notes_tenant_invoice_id", "credit_notes", ["tenant_id", "invoice_id"], None),
    ("ix_audit_log_tenant_created_at", "audit_log", ["tenant_id", "created_at"], None),
    (
        "ix_audit_log_tenant_entity_entity_id",
        "audit_log",
        ["tenant_id", "entity", "entity_id"],
        None,
    ),
    (
        "ix_webhook_events_received_at_unprocessed",
        "webhook_events",
        ["received_at"],
        "processed_at IS NULL",
    ),
]


def upgrade() -> None:
    for name, table, columns, where in INDEXES:
        op.create_index(
            op.f(name),
            table,
            columns,
            postgresql_where=sa.text(where) if where else None,
        )
    op.create_index(
        op.f("ix_sync_runs_tenant_data_source_id_started_at"),
        "sync_runs",
        ["tenant_id", "data_source_id", sa.text("started_at DESC")],
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_sync_runs_tenant_data_source_id_started_at"), table_name="sync_runs")
    for name, table, _columns, _where in reversed(INDEXES):
        op.drop_index(op.f(name), table_name=table)
