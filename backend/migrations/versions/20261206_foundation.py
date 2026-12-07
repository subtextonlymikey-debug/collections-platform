"""foundation: shared database functions

Creates the two functions every later migration relies on:

* set_updated_at()      trigger function: refreshes updated_at on every UPDATE, for ORM, raw SQL
                        and bulk updates alike (an ORM-only ``onupdate`` would miss those).
* app_current_tenant()  reads the tenant id the application set for this transaction
                        (``app.tenant_id``). NULL when unset, which makes every row level
                        security policy match nothing: no tenant means zero rows.

Requires PostgreSQL 13+ (gen_random_uuid() is built in).

Revision ID: 0002_foundation
Revises: 0001_baseline
Create Date: 2026-12-06
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002_foundation"
down_revision: str | None = "0001_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            NEW.updated_at = now();
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION app_current_tenant() RETURNS uuid
        LANGUAGE sql STABLE AS $$
            SELECT nullif(current_setting('app.tenant_id', true), '')::uuid
        $$
        """
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS app_current_tenant()")
    op.execute("DROP FUNCTION IF EXISTS set_updated_at()")
