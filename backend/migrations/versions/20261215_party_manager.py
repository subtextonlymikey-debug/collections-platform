"""party manager (P7): version, consent phone, merge pointer, opt-in source list, search indexes

Additive only. No new table, so row level security, policies and grants of ``parties`` already
apply. What it adds to ``parties``:

* ``version`` (integer, constant default 1) bumped by the existing ``bump_version()`` trigger
  function through ``trg_parties_bump_version``: the ETag of the API;
* ``opt_in_phone``: the phone number a consent was given for (same E.164 CHECK as phone_e164);
* ``merged_into_id``: composite foreign key (tenant_id, merged_into_id) to parties, never the row
  itself, and only ever set on a soft-deleted row;
* a CHECK that ``opt_in_source`` comes from the fixed list. Rows written before P7 may hold any
  free text, so they are relabelled ``legacy_unverified`` first (consent evidence is never
  invented: such a row keeps ``whatsapp_opt_in`` as it was, has no ``opt_in_phone``, and
  therefore never passes the consent rule);
* indexes (all start with tenant_id): prefix search with text_pattern_ops, exact GSTIN lookup,
  and the merge pointer.

Safe with data present: every new column is nullable or has a constant default (no table
rewrite), and the migration runs under the lock_timeout set in env.py. Index builds hold a write
lock on ``parties`` while they run, like every earlier migration; run it in a quiet period.

Revision ID: 0014_party_manager
Revises: 0013_ingest_layer
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014_party_manager"
down_revision: str | None = "0013_ingest_layer"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Repeated on purpose: a migration must never change when app/models/constants.py does.
OPT_IN_SOURCES = (
    "customer_reply",
    "signed_form",
    "website_form",
    "verbal_recorded",
    "imported_confirmed",
    "legacy_unverified",
)
SOURCE_LIST = ", ".join(f"'{value}'" for value in OPT_IN_SOURCES)

CHECKS = {
    "ck_parties_version_positive": "version >= 1",
    "ck_parties_opt_in_phone_e164_format": r"opt_in_phone ~ '^\+[1-9][0-9]{7,14}$'",
    "ck_parties_opt_in_source_valid": f"opt_in_source IS NULL OR opt_in_source IN ({SOURCE_LIST})",
    "ck_parties_not_merged_into_self": "merged_into_id IS NULL OR merged_into_id <> id",
    "ck_parties_merged_is_deleted": "merged_into_id IS NULL OR deleted_at IS NOT NULL",
}


def upgrade() -> None:
    op.add_column(
        "parties",
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
    )
    op.add_column("parties", sa.Column("opt_in_phone", sa.Text(), nullable=True))
    op.add_column("parties", sa.Column("merged_into_id", sa.Uuid(), nullable=True))

    # Relabel pre-P7 free-text consent sources so the CHECK below can be added. The table owner
    # is subject to FORCE ROW LEVEL SECURITY unless it is a superuser, and no tenant is set in a
    # migration, so row level security is lifted for this one statement (same transaction: a
    # failure rolls it back, and FORCE is restored before the migration ends).
    op.execute("ALTER TABLE parties NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE parties SET opt_in_source = 'legacy_unverified' "
        f"WHERE opt_in_source IS NOT NULL AND opt_in_source NOT IN ({SOURCE_LIST})"
    )
    op.execute("ALTER TABLE parties FORCE ROW LEVEL SECURITY")

    for name, condition in CHECKS.items():
        op.create_check_constraint(op.f(name), "parties", condition)
    op.create_foreign_key(
        op.f("fk_parties_tenant_id_merged_into_id_parties"),
        "parties",
        "parties",
        ["tenant_id", "merged_into_id"],
        ["tenant_id", "id"],
    )

    op.create_index(
        op.f("ix_parties_tenant_name_lower_pattern"),
        "parties",
        ["tenant_id", "name_lower"],
        postgresql_ops={"name_lower": "text_pattern_ops"},
    )
    op.create_index(
        op.f("ix_parties_tenant_gstin"),
        "parties",
        ["tenant_id", "gstin"],
        postgresql_where=sa.text("gstin IS NOT NULL"),
    )
    op.create_index(
        op.f("ix_parties_tenant_merged_into_id"),
        "parties",
        ["tenant_id", "merged_into_id"],
        postgresql_where=sa.text("merged_into_id IS NOT NULL"),
    )

    # bump_version() was created in 0011_tenant_config. Created last, so the relabelling above
    # did not count as an edit.
    op.execute(
        "CREATE TRIGGER trg_parties_bump_version BEFORE UPDATE ON parties "
        "FOR EACH ROW EXECUTE FUNCTION bump_version()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_parties_bump_version ON parties")
    op.drop_index(op.f("ix_parties_tenant_merged_into_id"), table_name="parties")
    op.drop_index(op.f("ix_parties_tenant_gstin"), table_name="parties")
    op.drop_index(op.f("ix_parties_tenant_name_lower_pattern"), table_name="parties")
    op.drop_constraint(op.f("fk_parties_tenant_id_merged_into_id_parties"), "parties")
    for name in reversed(list(CHECKS)):
        op.drop_constraint(op.f(name), "parties")
    op.drop_column("parties", "merged_into_id")
    op.drop_column("parties", "opt_in_phone")
    op.drop_column("parties", "version")
