"""security layer (P5): audit user agent and keyset index, rate limit counters

Additive only:
* audit_log.user_agent (nullable text) and an index for GET /audit: newest first, keyset
  pagination on (created_at, id), per tenant;
* rate_limit_counters: an UNLOGGED table for fixed-window rate limiting. No tenant_id and no row
  level security by design (keys are HMAC digests). The runtime role gets SELECT, INSERT, UPDATE
  and DELETE (the worker purges old windows through the same role).

Revision ID: 0012_security_layer
Revises: 0011_tenant_config
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_security_layer"
down_revision: str | None = "0011_tenant_config"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = "app_runtime"


def upgrade() -> None:
    op.add_column("audit_log", sa.Column("user_agent", sa.Text(), nullable=True))
    op.create_index(
        op.f("ix_audit_log_tenant_created_at_id"),
        "audit_log",
        ["tenant_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )

    op.create_table(
        "rate_limit_counters",
        sa.Column("id", sa.Uuid(), nullable=False, server_default=sa.text("gen_random_uuid()")),
        sa.Column("bucket_key", sa.Text(), nullable=False),
        sa.Column("window_start", sa.BigInteger(), nullable=False),
        sa.Column("hits", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rate_limit_counters")),
        sa.UniqueConstraint(
            "bucket_key", "window_start",
            name=op.f("uq_rate_limit_counters_bucket_key_window_start"),
        ),
        prefixes=["UNLOGGED"],
    )  # fmt: skip
    op.execute(
        "CREATE TRIGGER trg_rate_limit_counters_set_updated_at BEFORE UPDATE ON "
        "rate_limit_counters FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON rate_limit_counters TO {ROLE}")


def downgrade() -> None:
    op.drop_table("rate_limit_counters")
    op.drop_index(op.f("ix_audit_log_tenant_created_at_id"), table_name="audit_log")
    op.drop_column("audit_log", "user_agent")
