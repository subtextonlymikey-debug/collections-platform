"""row level security and database roles

Tenant isolation lives in the DATABASE, so a forgotten ``WHERE tenant_id = ...`` in application
code cannot leak data.

* ``app_runtime`` is a NOLOGIN group role that holds the application's privileges. It is not the
  owner and has NOBYPASSRLS. The actual login role (named in APP_DATABASE_URL) is created by
  migrations/env.py and made a member of it.
* Every table with tenant_id gets ENABLE + FORCE row level security and one policy:
  rows are visible/changeable only when tenant_id = app_current_tenant(), i.e. the value the
  application set with ``tenant_session()``. No tenant set -> NULL -> zero rows. Policies apply to
  every role (not only app_runtime), so even the owner must set a tenant (FORCE).
* ``tenants`` and ``webhook_events`` have no RLS (see docs/database.md) and are protected by
  grants instead.
* Financial tables get NO DELETE privilege. audit_log gets only SELECT and INSERT.

Roles are cluster-wide, not per database, so creating one is idempotent and the downgrade does
NOT drop it (other databases on the same server may use it).

When a later task adds a table, it must repeat the pattern here (RLS, policy, grants).

Revision ID: 0006_rls_roles
Revises: 0005_operations
Create Date: 2026-12-06
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006_rls_roles"
down_revision: str | None = "0005_operations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = "app_runtime"

# Tables that get row level security (everything with tenant_id except webhook_events).
RLS_TABLES = (
    "users",
    "data_sources",
    "api_keys",
    "parties",
    "invoices",
    "payments",
    "payment_allocations",
    "credit_notes",
    "sync_runs",
    "audit_log",
)

# What the application role may do. No DELETE on financial data: use deleted_at.
GRANTS = {
    "tenants": "SELECT, INSERT, UPDATE",
    "users": "SELECT, INSERT, UPDATE, DELETE",
    "data_sources": "SELECT, INSERT, UPDATE, DELETE",
    "api_keys": "SELECT, INSERT, UPDATE, DELETE",
    "parties": "SELECT, INSERT, UPDATE",
    "invoices": "SELECT, INSERT, UPDATE",
    "payments": "SELECT, INSERT, UPDATE",
    "payment_allocations": "SELECT, INSERT, UPDATE",
    "credit_notes": "SELECT, INSERT, UPDATE",
    "sync_runs": "SELECT, INSERT, UPDATE, DELETE",
    "audit_log": "SELECT, INSERT",  # append-only
    "webhook_events": "SELECT, INSERT",
}

TENANT_MATCH = "tenant_id = app_current_tenant()"


def upgrade() -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}') THEN
                CREATE ROLE {ROLE} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
            END IF;
        END
        $$
        """
    )
    op.execute(f"GRANT USAGE ON SCHEMA public TO {ROLE}")

    for table in RLS_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        if table == "audit_log":
            # Append-only: read and insert policies only. No UPDATE/DELETE policy exists.
            op.execute(
                f"CREATE POLICY tenant_read ON {table} FOR SELECT "
                f"USING ({TENANT_MATCH})"
            )
            op.execute(
                f"CREATE POLICY tenant_insert ON {table} FOR INSERT "
                f"WITH CHECK ({TENANT_MATCH})"
            )
        else:
            op.execute(
                f"CREATE POLICY tenant_isolation ON {table} FOR ALL "
                f"USING ({TENANT_MATCH}) WITH CHECK ({TENANT_MATCH})"
            )

    for table, privileges in GRANTS.items():
        op.execute(f"GRANT {privileges} ON {table} TO {ROLE}")
    # webhook_events: once the tenant is resolved, the worker may fill in these columns only.
    op.execute(f"GRANT UPDATE (tenant_id, processed_at, error) ON webhook_events TO {ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE UPDATE (tenant_id, processed_at, error) ON webhook_events FROM {ROLE}")
    for table in GRANTS:
        op.execute(f"REVOKE ALL ON {table} FROM {ROLE}")
    for table in RLS_TABLES:
        if table == "audit_log":
            op.execute(f"DROP POLICY IF EXISTS tenant_read ON {table}")
            op.execute(f"DROP POLICY IF EXISTS tenant_insert ON {table}")
        else:
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {ROLE}")
    # The role itself is intentionally kept: roles are cluster-wide.
