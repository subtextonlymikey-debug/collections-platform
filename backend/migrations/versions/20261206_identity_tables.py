"""identity tables: tenants, users, data_sources, api_keys

Revision ID: 0003_identity
Revises: 0002_foundation
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_identity"
down_revision: str | None = "0002_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("tenants", "users", "data_sources", "api_keys")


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


def _tenant_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id"], ["tenants.id"], name=op.f(f"fk_{table}_tenant_id_tenants")
    )


def _touch(table: str) -> None:
    op.execute(
        f"CREATE TRIGGER trg_{table}_set_updated_at BEFORE UPDATE ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
    )


def upgrade() -> None:
    op.create_table(
        "tenants",
        _id(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'active'")),
        sa.Column("plan", sa.Text(), nullable=False, server_default=sa.text("'trial'")),
        sa.Column("timezone", sa.Text(), nullable=False, server_default=sa.text("'Asia/Kolkata'")),
        sa.Column("send_window_start", sa.Time(), nullable=False, server_default=sa.text("'09:00'")),
        sa.Column("send_window_end", sa.Time(), nullable=False, server_default=sa.text("'19:00'")),
        *_stamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tenants")),
        sa.UniqueConstraint("slug", name=op.f("uq_tenants_slug")),
        sa.CheckConstraint(
            "status IN ('active', 'suspended')", name=op.f("ck_tenants_status_valid")
        ),
        sa.CheckConstraint(
            "slug ~ '^[a-z0-9][a-z0-9-]{1,62}$'", name=op.f("ck_tenants_slug_format")
        ),
        sa.CheckConstraint(
            "send_window_start < send_window_end", name=op.f("ck_tenants_send_window_order")
        ),
    )

    op.create_table(
        "users",
        _id(),
        _tenant_id(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=True),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        *_stamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        _tenant_fk("users"),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_users_tenant_id_id")),
        sa.CheckConstraint(
            "role IN ('owner', 'accountant', 'staff', 'viewer')", name=op.f("ck_users_role_valid")
        ),
    )
    op.create_index(
        op.f("uq_users_tenant_lower_email"),
        "users",
        ["tenant_id", sa.text("lower(email)")],
        unique=True,
    )

    op.create_table(
        "data_sources",
        _id(),
        _tenant_id(),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'active'")),
        sa.Column(
            "config", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("agent_version", sa.Text(), nullable=True),
        sa.Column("agent_status", sa.Text(), nullable=True),
        *_stamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_data_sources")),
        _tenant_fk("data_sources"),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_data_sources_tenant_id_id")),
        sa.CheckConstraint(
            "kind IN ('tally', 'csv', 'google_sheets', 'zoho_books', 'desktop_export', "
            "'email_pdf', 'whatsapp_entry', 'api', 'manual')",
            name=op.f("ck_data_sources_kind_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'paused', 'error', 'disabled')",
            name=op.f("ck_data_sources_status_valid"),
        ),
        sa.CheckConstraint(
            "agent_status IS NULL OR agent_status IN ('online', 'offline', 'error', 'updating')",
            name=op.f("ck_data_sources_agent_status_valid"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(config) = 'object'", name=op.f("ck_data_sources_config_is_object")
        ),
        sa.CheckConstraint(
            "NOT (config ?| ARRAY['password', 'secret', 'token', 'api_key', 'apikey', "
            "'access_token', 'refresh_token', 'client_secret', 'private_key'])",
            name=op.f("ck_data_sources_config_no_secret_keys"),
        ),
    )

    op.create_table(
        "api_keys",
        _id(),
        _tenant_id(),
        sa.Column("data_source_id", sa.Uuid(), nullable=True),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("key_prefix", sa.Text(), nullable=False),
        sa.Column("key_hash", sa.Text(), nullable=False),
        sa.Column(
            "scopes", postgresql.ARRAY(sa.Text()), nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        *_stamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_api_keys")),
        _tenant_fk("api_keys"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "data_source_id"],
            ["data_sources.tenant_id", "data_sources.id"],
            name=op.f("fk_api_keys_tenant_id_data_source_id_data_sources"),
        ),
        sa.UniqueConstraint("key_prefix", name=op.f("uq_api_keys_key_prefix")),
    )  # fmt: skip

    for table in TABLES:
        _touch(table)


def downgrade() -> None:
    op.drop_table("api_keys")
    op.drop_table("data_sources")
    op.drop_index(op.f("uq_users_tenant_lower_email"), table_name="users")
    op.drop_table("users")
    op.drop_table("tenants")
