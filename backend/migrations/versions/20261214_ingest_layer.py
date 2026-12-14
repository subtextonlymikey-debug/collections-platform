"""ingest layer (P6): source tracking on records, batch counters and result on sync_runs

Additive only: nullable columns, or NOT NULL with a constant server default. No new table, so
row level security, policies and grants of the existing tables already apply.

Revision ID: 0013_ingest_layer
Revises: 0012_security_layer
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013_ingest_layer"
down_revision: str | None = "0012_security_layer"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COUNTS = ("created", "updated", "unchanged", "rejected")
COLUMNS = {
    "parties": ("source_hash", "last_synced_at", "missing_since"),
    "invoices": ("missing_since",),
    "payments": ("source_id", "source_hash", "last_synced_at", "missing_since"),
    "credit_notes": ("missing_since",),
}


def _column(name: str) -> sa.Column:
    text_column = name in ("source_id", "source_hash")
    return sa.Column(name, sa.Text() if text_column else sa.DateTime(timezone=True))


def upgrade() -> None:
    for table, names in COLUMNS.items():
        for name in names:
            op.add_column(table, _column(name))
    op.create_index(
        "uq_payments_source",
        "payments",
        ["tenant_id", "data_source_id", "source_id"],
        unique=True,
        postgresql_where=sa.text("source_id IS NOT NULL"),
    )

    op.add_column("sync_runs", sa.Column("batch_id", sa.Text()))
    op.add_column(
        "sync_runs",
        sa.Column("snapshot", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    for count in COUNTS:
        op.add_column(
            "sync_runs",
            sa.Column(f"{count}_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        )
        op.create_check_constraint(
            op.f(f"ck_sync_runs_{count}_count_non_negative"), "sync_runs", f"{count}_count >= 0"
        )
    op.add_column("sync_runs", sa.Column("result", postgresql.JSONB()))
    op.add_column("sync_runs", sa.Column("raw_payload", postgresql.JSONB()))
    op.create_index(
        "uq_sync_runs_batch",
        "sync_runs",
        ["tenant_id", "data_source_id", "batch_id"],
        unique=True,
        postgresql_where=sa.text("batch_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_sync_runs_batch", table_name="sync_runs")
    op.drop_column("sync_runs", "raw_payload")
    op.drop_column("sync_runs", "result")
    for count in COUNTS:
        op.drop_constraint(op.f(f"ck_sync_runs_{count}_count_non_negative"), "sync_runs")
        op.drop_column("sync_runs", f"{count}_count")
    op.drop_column("sync_runs", "snapshot")
    op.drop_column("sync_runs", "batch_id")
    op.drop_index("uq_payments_source", table_name="payments")
    for table, names in COLUMNS.items():
        for name in names:
            op.drop_column(table, name)
