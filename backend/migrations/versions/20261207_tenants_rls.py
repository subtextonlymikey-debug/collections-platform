"""row level security on tenants: a tenant can only UPDATE its own row

Before this, the runtime role could UPDATE any row of ``tenants``, so code running for one tenant
could edit another tenant's name, plan or status. Now:

* SELECT stays open (needed before a tenant is known, e.g. slug lookup at login; P3 may narrow it).
* INSERT stays open (tenant sign-up happens before a tenant exists).
* UPDATE is allowed only where id = app_current_tenant(); no tenant set means no row.
* There is still no DELETE privilege.

RLS is ENABLED but not FORCED on this table: the owner role keeps full access for administration
(the runtime role is never the owner, so the policies always apply to it).

Revision ID: 0008_tenants_rls
Revises: 0007_indexes
Create Date: 2026-12-07
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008_tenants_rls"
down_revision: str | None = "0007_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE tenants ENABLE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY tenants_read ON tenants FOR SELECT USING (true)")
    op.execute("CREATE POLICY tenants_insert ON tenants FOR INSERT WITH CHECK (true)")
    op.execute(
        "CREATE POLICY tenants_update_own ON tenants FOR UPDATE "
        "USING (id = app_current_tenant()) WITH CHECK (id = app_current_tenant())"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenants_update_own ON tenants")
    op.execute("DROP POLICY IF EXISTS tenants_insert ON tenants")
    op.execute("DROP POLICY IF EXISTS tenants_read ON tenants")
    op.execute("ALTER TABLE tenants DISABLE ROW LEVEL SECURITY")
