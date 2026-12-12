"""tenant profile, tenant settings and holidays (P4)

Additive only: three new tables, backfilled for every existing tenant, so no tenant is ever
without settings. Backfill happens BEFORE row level security is switched on (a non-superuser owner
would otherwise be blocked by FORCE). The old tenants.timezone and tenants.send_window_* columns
are left in place (additive migrations only); tenant_settings is now the source of truth.

Follows the "Adding a table" checklist in docs/database.md: tenant_id, composite foreign keys,
updated_at trigger, ENABLE + FORCE row level security with a policy, grants (no DELETE on
profile or settings).

Extra database protections:
* ``version`` is bumped by a trigger on every UPDATE (the API's ETag), so it cannot be skipped;
* a trigger caps holidays at 200 per tenant, taking a lock on the tenant's settings row so two
  concurrent inserts cannot both slip under the limit.

NOTE FOR THE PR: down_revision below is 0008 because P3 is not in this branch. Rebase onto P3 and
point it at P3's newest migration (there must be exactly one head: ``alembic heads``).

Revision ID: 0011_tenant_config
Revises: 0010_auth_rls_functions
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_tenant_config"
down_revision: str | None = "0010_auth_rls_functions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = "app_runtime"
TABLES = ("tenant_profile", "tenant_settings", "tenant_holidays")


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


def _tenant(table: str) -> list:
    return [
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f(f"fk_{table}_tenant_id_tenants")
        ),
    ]


def _updated_by(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "updated_by"],
        ["users.tenant_id", "users.id"],
        name=op.f(f"fk_{table}_tenant_id_updated_by_users"),
    )


def upgrade() -> None:
    op.create_table(
        "tenant_profile",
        _id(),
        sa.Column("legal_name", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("gstin", sa.Text(), nullable=True),
        sa.Column("pan", sa.Text(), nullable=True),
        sa.Column("address_line1", sa.Text(), nullable=True),
        sa.Column("address_line2", sa.Text(), nullable=True),
        sa.Column("city", sa.Text(), nullable=True),
        sa.Column("state_code", sa.Text(), nullable=True),
        sa.Column("pincode", sa.Text(), nullable=True),
        sa.Column("contact_phone", sa.Text(), nullable=True),
        sa.Column("contact_email", sa.Text(), nullable=True),
        sa.Column("brand_color", sa.Text(), nullable=True),
        sa.Column("logo", sa.LargeBinary(), nullable=True),
        sa.Column("logo_content_type", sa.Text(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        *_stamps(),
        *_tenant("tenant_profile"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tenant_profile")),
        _updated_by("tenant_profile"),
        sa.UniqueConstraint("tenant_id", name=op.f("uq_tenant_profile_tenant_id")),
        sa.CheckConstraint(
            r"char_length(legal_name) BETWEEN 1 AND 200 AND legal_name = btrim(legal_name) AND legal_name !~ '[[:cntrl:]]'",
            name=op.f("ck_tenant_profile_legal_name_valid"),
        ),
        sa.CheckConstraint(
            r"char_length(display_name) BETWEEN 1 AND 200 AND display_name = btrim(display_name) AND display_name !~ '[[:cntrl:]]'",
            name=op.f("ck_tenant_profile_display_name_valid"),
        ),
        sa.CheckConstraint(
            r"address_line1 IS NULL OR (char_length(address_line1) BETWEEN 1 AND 200 AND address_line1 = btrim(address_line1) AND address_line1 !~ '[[:cntrl:]]')",
            name=op.f("ck_tenant_profile_address_line1_valid"),
        ),
        sa.CheckConstraint(
            r"address_line2 IS NULL OR (char_length(address_line2) BETWEEN 1 AND 200 AND address_line2 = btrim(address_line2) AND address_line2 !~ '[[:cntrl:]]')",
            name=op.f("ck_tenant_profile_address_line2_valid"),
        ),
        sa.CheckConstraint(
            r"city IS NULL OR (char_length(city) BETWEEN 1 AND 100 AND city = btrim(city) AND city !~ '[[:cntrl:]]')",
            name=op.f("ck_tenant_profile_city_valid"),
        ),
        sa.CheckConstraint(
            r"gstin IS NULL OR gstin ~ '^(0[1-9]|[12][0-9]|3[0-8]|97|99)[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$'",
            name=op.f("ck_tenant_profile_gstin_format"),
        ),
        sa.CheckConstraint(
            r"pan IS NULL OR pan ~ '^[A-Z]{5}[0-9]{4}[A-Z]$'",
            name=op.f("ck_tenant_profile_pan_format"),
        ),
        sa.CheckConstraint(
            r"state_code IS NULL OR state_code ~ '^(0[1-9]|[12][0-9]|3[0-8])$'",
            name=op.f("ck_tenant_profile_state_code_valid"),
        ),
        sa.CheckConstraint(
            r"pincode IS NULL OR pincode ~ '^[1-9][0-9]{5}$'",
            name=op.f("ck_tenant_profile_pincode_format"),
        ),
        sa.CheckConstraint(
            r"contact_phone IS NULL OR contact_phone ~ '^\+91[6-9][0-9]{9}$'",
            name=op.f("ck_tenant_profile_contact_phone_format"),
        ),
        sa.CheckConstraint(
            r"contact_email IS NULL OR (char_length(contact_email) <= 254 AND contact_email = lower(contact_email) AND contact_email ~ '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$')",
            name=op.f("ck_tenant_profile_contact_email_valid"),
        ),
        sa.CheckConstraint(
            r"brand_color IS NULL OR brand_color ~ '^#[0-9A-F]{6}$'",
            name=op.f("ck_tenant_profile_brand_color_format"),
        ),
        sa.CheckConstraint(
            r"logo IS NULL OR octet_length(logo) BETWEEN 1 AND 262144",
            name=op.f("ck_tenant_profile_logo_size"),
        ),
        sa.CheckConstraint(
            r"(logo IS NULL AND logo_content_type IS NULL) OR (logo IS NOT NULL AND logo_content_type IS NOT NULL AND ((logo_content_type = 'image/png' AND substring(logo FROM 1 FOR 8) = '\x89504e470d0a1a0a'::bytea AND substring(logo FROM 13 FOR 4) = '\x49484452'::bytea) OR (logo_content_type = 'image/jpeg' AND substring(logo FROM 1 FOR 3) = '\xffd8ff'::bytea)))",
            name=op.f("ck_tenant_profile_logo_matches_type"),
        ),
        sa.CheckConstraint(
            r"version >= 1",
            name=op.f("ck_tenant_profile_version_positive"),
        ),
    )

    op.create_table(
        "tenant_settings",
        _id(),
        sa.Column("timezone", sa.Text(), nullable=False, server_default=sa.text("'Asia/Kolkata'")),
        sa.Column("default_language", sa.Text(), nullable=False, server_default=sa.text("'en'")),
        sa.Column("default_credit_days", sa.Integer(), nullable=False, server_default=sa.text("30")),
        sa.Column(
            "financial_year_start_month", sa.Integer(), nullable=False,
            server_default=sa.text("4"),
        ),
        sa.Column("contact_window_start", sa.Time(), nullable=False, server_default=sa.text("'09:00'")),
        sa.Column("contact_window_end", sa.Time(), nullable=False, server_default=sa.text("'19:00'")),
        sa.Column("contact_days_mask", sa.SmallInteger(), nullable=False, server_default=sa.text("63")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        *_stamps(),
        *_tenant("tenant_settings"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tenant_settings")),
        _updated_by("tenant_settings"),
        sa.UniqueConstraint("tenant_id", name=op.f("uq_tenant_settings_tenant_id")),
        sa.CheckConstraint(
            r"char_length(timezone) BETWEEN 1 AND 64 AND timezone ~ '^[A-Za-z0-9_+/-]+$'",
            name=op.f("ck_tenant_settings_timezone_format"),
        ),
        sa.CheckConstraint(
            r"default_language IN ('en', 'hi', 'mr')",
            name=op.f("ck_tenant_settings_language_valid"),
        ),
        sa.CheckConstraint(
            r"default_credit_days BETWEEN 0 AND 365",
            name=op.f("ck_tenant_settings_credit_days_range"),
        ),
        sa.CheckConstraint(
            r"financial_year_start_month BETWEEN 1 AND 12",
            name=op.f("ck_tenant_settings_fy_start_month_range"),
        ),
        sa.CheckConstraint(
            r"contact_days_mask BETWEEN 1 AND 127",
            name=op.f("ck_tenant_settings_contact_days_not_empty"),
        ),
        sa.CheckConstraint(
            r"contact_window_start >= TIME '08:00'",
            name=op.f("ck_tenant_settings_window_not_before_0800"),
        ),
        sa.CheckConstraint(
            r"contact_window_end <= TIME '21:00'",
            name=op.f("ck_tenant_settings_window_not_after_2100"),
        ),
        sa.CheckConstraint(
            r"contact_window_end - contact_window_start >= INTERVAL '1 hour'",
            name=op.f("ck_tenant_settings_window_min_one_hour"),
        ),
        sa.CheckConstraint(
            r"version >= 1",
            name=op.f("ck_tenant_settings_version_positive"),
        ),
    )  # fmt: skip

    op.create_table(
        "tenant_holidays",
        _id(),
        sa.Column("holiday_date", sa.Date(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        *_stamps(),
        *_tenant("tenant_holidays"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tenant_holidays")),
        sa.UniqueConstraint(
            "tenant_id", "holiday_date", name=op.f("uq_tenant_holidays_tenant_id_holiday_date")
        ),
        sa.CheckConstraint(
            r"char_length(name) BETWEEN 1 AND 100 AND name = btrim(name) AND name !~ '[[:cntrl:]]'",
            name=op.f("ck_tenant_holidays_name_valid"),
        ),
    )

    # --- backfill: every existing tenant gets default rows (before RLS is switched on) --------
    op.execute(
        """
        INSERT INTO tenant_profile (tenant_id, legal_name, display_name)
        SELECT t.id, n.name, n.name
          FROM tenants t
         CROSS JOIN LATERAL (
               SELECT COALESCE(
                          NULLIF(btrim(left(btrim(regexp_replace(t.name, '[[:cntrl:]]', '', 'g')), 200)), ''),
                          t.slug) AS name
         ) n
        ON CONFLICT DO NOTHING
        """
    )
    op.execute(
        """
        INSERT INTO tenant_settings (tenant_id, timezone, contact_window_start, contact_window_end)
        SELECT t.id,
               CASE WHEN EXISTS (SELECT 1 FROM pg_timezone_names z WHERE z.name = t.timezone)
                         AND t.timezone ~ '^[A-Za-z0-9_+/-]+$'
                    THEN t.timezone ELSE 'Asia/Kolkata' END,
               CASE WHEN w.ok THEN t.send_window_start ELSE TIME '09:00' END,
               CASE WHEN w.ok THEN t.send_window_end ELSE TIME '19:00' END
          FROM tenants t
         CROSS JOIN LATERAL (
               SELECT t.send_window_start >= TIME '08:00'
                  AND t.send_window_end <= TIME '21:00'
                  AND t.send_window_end - t.send_window_start >= INTERVAL '1 hour' AS ok
         ) w
        ON CONFLICT DO NOTHING
        """
    )

    # --- triggers ------------------------------------------------------------------------------
    for table in TABLES:
        op.execute(
            f"CREATE TRIGGER trg_{table}_set_updated_at BEFORE UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
        )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION bump_version() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            NEW.version = OLD.version + 1;
            RETURN NEW;
        END
        $$
        """
    )
    for table in ("tenant_profile", "tenant_settings"):
        op.execute(
            f"CREATE TRIGGER trg_{table}_bump_version BEFORE UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION bump_version()"
        )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION enforce_holiday_limit() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            holidays integer;
        BEGIN
            -- Serialise concurrent inserts for one tenant on its settings row.
            PERFORM 1 FROM tenant_settings WHERE tenant_id = NEW.tenant_id FOR NO KEY UPDATE;
            SELECT count(*) INTO holidays FROM tenant_holidays WHERE tenant_id = NEW.tenant_id;
            IF holidays >= 200 THEN
                RAISE EXCEPTION 'at most 200 holidays per tenant'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER trg_tenant_holidays_limit BEFORE INSERT ON tenant_holidays "
        "FOR EACH ROW EXECUTE FUNCTION enforce_holiday_limit()"
    )

    # --- row level security and grants ---------------------------------------------------------
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} FOR ALL "
            "USING (tenant_id = app_current_tenant()) WITH CHECK (tenant_id = app_current_tenant())"
        )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON tenant_profile TO {ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON tenant_settings TO {ROLE}")
    op.execute(f"GRANT SELECT, INSERT, DELETE ON tenant_holidays TO {ROLE}")


def downgrade() -> None:
    op.drop_table("tenant_holidays")
    op.drop_table("tenant_settings")
    op.drop_table("tenant_profile")
    op.execute("DROP FUNCTION IF EXISTS enforce_holiday_limit()")
    op.execute("DROP FUNCTION IF EXISTS bump_version()")
