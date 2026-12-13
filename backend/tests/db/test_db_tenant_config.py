"""P4 tables on a real PostgreSQL: one row per tenant, version trigger, holiday cap, isolation."""

from __future__ import annotations

import threading
import uuid
from datetime import date, time

import pytest
from alembic import command
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import IntegrityError, ProgrammingError

from app.db import system_session, tenant_session
from app.models import TenantHoliday, TenantProfile, TenantSettings, User


def one(db, tenant, model, column):
    with tenant_session(tenant.id, engine=db.app_engine) as session:
        return session.execute(select(getattr(model, column))).scalar_one()


# --- exactly one profile and one settings row per tenant ---


@pytest.mark.parametrize(
    ("model", "values", "constraint"),
    [
        (TenantProfile, {"legal_name": "Again", "display_name": "Again"},
         "uq_tenant_profile_tenant_id"),
        (TenantSettings, {}, "uq_tenant_settings_tenant_id"),
    ],
)
def test_a_tenant_cannot_have_two_profile_or_settings_rows(
    migrated_db, tenant_a, model, values, constraint
):
    with pytest.raises(IntegrityError) as error:
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            session.execute(insert(model).values(tenant_id=tenant_a.id, **values))
    assert error.value.orig.diag.constraint_name == constraint


def test_settings_defaults_are_the_documented_ones(migrated_db, tenant_a):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        row = session.execute(select(TenantSettings)).scalar_one()
    assert row.timezone == "Asia/Kolkata"
    assert row.default_language == "en"
    assert row.default_credit_days == 30
    assert row.financial_year_start_month == 4
    assert (row.contact_window_start, row.contact_window_end) == (time(9, 0), time(19, 0))
    assert row.contact_days_mask == 0b0111111  # Monday to Saturday
    assert row.version == 1


# --- version: bumped by the database on every update (it is the ETag) ---


def test_version_is_bumped_by_every_update_even_raw_sql(migrated_db, tenant_a):
    assert one(migrated_db, tenant_a, TenantProfile, "version") == 1
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        session.execute(text("UPDATE tenant_profile SET city = 'Pune'"))
    assert one(migrated_db, tenant_a, TenantProfile, "version") == 2
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        session.execute(update(TenantProfile).values(version=99, city="Mumbai"))  # cannot choose
    assert one(migrated_db, tenant_a, TenantProfile, "version") == 3
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        session.execute(update(TenantSettings).values(default_credit_days=45))
    assert one(migrated_db, tenant_a, TenantSettings, "version") == 2


def test_update_where_version_matches_is_the_safe_concurrent_edit(migrated_db, tenant_a):
    """Two clients read version 1; the first write wins, the second changes zero rows."""
    def edit(city: str) -> int:
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            result = session.execute(
                update(TenantProfile).where(TenantProfile.version == 1).values(city=city)
            )
            return result.rowcount

    assert edit("First") == 1
    assert edit("Second") == 0
    assert one(migrated_db, tenant_a, TenantProfile, "city") == "First"


# --- holidays: unique per date, at most 200 per tenant ---


def add_holidays(db, tenant, count: int, start: date = date(2030, 1, 1)) -> None:
    sql = text(
        "INSERT INTO tenant_holidays (tenant_id, holiday_date, name) "
        "SELECT :t, CAST(:start AS date) + g, 'Holiday ' || g FROM generate_series(1, :n) g"
    )
    with tenant_session(tenant.id, engine=db.app_engine) as session:
        session.execute(sql, {"t": tenant.id, "start": start, "n": count})


def holiday_count(db, tenant) -> int:
    with tenant_session(tenant.id, engine=db.app_engine) as session:
        return session.execute(select(func.count()).select_from(TenantHoliday)).scalar_one()


def test_the_same_holiday_date_cannot_be_added_twice(migrated_db, tenant_a):
    with pytest.raises(IntegrityError) as error:
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            session.execute(
                insert(TenantHoliday).values(
                    tenant_id=tenant_a.id, holiday_date=date(2026, 10, 20), name="Again"
                )
            )
    assert error.value.orig.diag.constraint_name == "uq_tenant_holidays_tenant_id_holiday_date"


def test_two_tenants_can_have_a_holiday_on_the_same_date(migrated_db, tenant_a, tenant_b):
    assert holiday_count(migrated_db, tenant_a) == holiday_count(migrated_db, tenant_b) == 1


def test_the_200_holiday_limit(migrated_db, tenant_a):
    add_holidays(migrated_db, tenant_a, 199)  # 1 from the fixture + 199 = 200
    assert holiday_count(migrated_db, tenant_a) == 200
    with pytest.raises(IntegrityError) as error:
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            session.execute(
                insert(TenantHoliday).values(
                    tenant_id=tenant_a.id, holiday_date=date(2040, 1, 1), name="201st"
                )
            )
    assert error.value.orig.sqlstate == "23514"
    assert "200 holidays" in str(error.value.orig)
    assert holiday_count(migrated_db, tenant_a) == 200


def test_the_limit_is_per_tenant(migrated_db, tenant_a, tenant_b):
    add_holidays(migrated_db, tenant_a, 199)
    add_holidays(migrated_db, tenant_b, 5)  # tenant A being full does not affect B
    assert holiday_count(migrated_db, tenant_b) == 6


def test_two_concurrent_inserts_cannot_both_slip_under_the_limit(migrated_db, tenant_a):
    add_holidays(migrated_db, tenant_a, 198)  # 199 in total: room for exactly one more
    engine = migrated_db.app_engine
    outcome: dict[str, object] = {}

    def second_client() -> None:
        try:
            with tenant_session(tenant_a.id, engine=engine) as session:
                session.execute(
                    insert(TenantHoliday).values(
                        tenant_id=tenant_a.id, holiday_date=date(2041, 1, 2), name="B"
                    )
                )
            outcome["second"] = "inserted"
        except IntegrityError as error:
            outcome["second"] = error.orig.sqlstate

    with engine.connect() as first:
        first.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant_a.id)}
        )
        first.execute(
            insert(TenantHoliday).values(
                tenant_id=tenant_a.id, holiday_date=date(2041, 1, 1), name="A"
            )
        )  # holds the tenant's settings-row lock until commit
        worker = threading.Thread(target=second_client)
        worker.start()
        worker.join(timeout=1.0)
        assert worker.is_alive(), "the second insert should be waiting for the first"
        first.commit()
        worker.join(timeout=20)
    assert not worker.is_alive()
    assert outcome["second"] == "23514"  # it saw the first row and refused
    assert holiday_count(migrated_db, tenant_a) == 200


# --- isolation on the new tables (as the runtime role) ---


@pytest.mark.parametrize("model", [TenantProfile, TenantSettings, TenantHoliday])
def test_update_or_delete_without_where_never_touches_another_tenant(
    migrated_db, tenant_a, tenant_b, model
):
    column = {TenantProfile: "city", TenantSettings: "default_credit_days"}.get(model)
    if column:
        value = "Pune" if model is TenantProfile else 77
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            assert session.execute(update(model).values({column: value})).rowcount == 1
        assert one(migrated_db, tenant_b, model, column) != value
    else:  # holidays are deletable
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            assert session.execute(delete(model)).rowcount == 1
        assert holiday_count(migrated_db, tenant_b) == 1


@pytest.mark.parametrize("model", [TenantProfile, TenantSettings])
def test_profile_and_settings_cannot_be_deleted_by_the_application(migrated_db, tenant_a, model):
    with pytest.raises(ProgrammingError) as error:
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            session.execute(delete(model))
    assert "permission denied" in str(error.value)


def test_cannot_write_profile_settings_or_holidays_for_another_tenant(
    migrated_db, tenant_a, tenant_b
):
    for model, values in (
        (TenantHoliday, {"holiday_date": date(2031, 1, 1), "name": "planted"}),
        (TenantProfile, {"legal_name": "x", "display_name": "x"}),
        (TenantSettings, {}),
    ):
        with pytest.raises(ProgrammingError) as error:
            with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
                session.execute(insert(model).values(tenant_id=tenant_b.id, **values))
        assert "row-level security" in str(error.value)


def test_updated_by_cannot_point_at_another_tenants_user(migrated_db, tenant_a, tenant_b):
    with pytest.raises(IntegrityError) as error:
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            session.execute(update(TenantProfile).values(updated_by=tenant_b.user_id))
    assert (
        error.value.orig.diag.constraint_name == "fk_tenant_profile_tenant_id_updated_by_users"
    )
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        session.execute(update(TenantProfile).values(updated_by=tenant_a.user_id))  # own user: ok
        assert session.execute(select(User.id)).scalar_one() == tenant_a.user_id


def test_the_logo_is_stored_and_read_back_byte_for_byte(migrated_db, tenant_a):
    png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(range(256))
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        session.execute(update(TenantProfile).values(logo=png, logo_content_type="image/png"))
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        profile = session.execute(select(TenantProfile)).scalar_one()
        assert profile.logo == png
        assert profile.logo_content_type == "image/png"


# --- backfill: existing tenants get default rows from the migration ---


def test_existing_tenants_are_backfilled_with_defaults_and_tidied_values(make_database):
    """Tenants that exist BEFORE this migration (including ones with awkward legacy values)."""
    database = make_database(migrate=False)
    config = database.alembic_config()
    command.upgrade(config, "0010_auth_rls_functions")
    good, odd, blank = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with system_session(engine=database.app_engine) as session:
        for tenant_id, name, slug, zone, start, end in (
            (good, "Acme Traders", "acme", "Asia/Dubai", "10:00", "12:00"),
            (odd, "  Padded\x07 Name  " + "x" * 300, "odd-one", "Not/AZone", "06:00", "23:00"),
            (blank, "\x07\x08", "blank-name", "Asia/Kolkata", "09:00", "19:00"),
        ):
            session.execute(
                text("INSERT INTO tenants (id, name, slug, timezone, send_window_start, "
                     "send_window_end) VALUES (:i, :n, :s, :z, :a, :b)"),
                {"i": tenant_id, "n": name, "s": slug, "z": zone, "a": start, "b": end},
            )

    command.upgrade(config, "head")

    with database.owner_engine.connect() as connection:  # owner is a superuser in CI
        profiles = {
            row.tenant_id: row
            for row in connection.execute(text("SELECT * FROM tenant_profile")).all()
        }
        settings = {
            row.tenant_id: row
            for row in connection.execute(text("SELECT * FROM tenant_settings")).all()
        }
    assert set(profiles) == set(settings) == {good, odd, blank}  # nobody is left without rows
    assert profiles[good].legal_name == profiles[good].display_name == "Acme Traders"
    assert profiles[odd].legal_name.startswith("Padded Name")
    assert len(profiles[odd].legal_name) <= 200
    assert profiles[blank].legal_name == "blank-name"  # nothing usable: falls back to the slug
    assert (settings[good].timezone, settings[good].contact_window_start) == (
        "Asia/Dubai", time(10, 0)
    )
    assert settings[good].contact_window_end == time(12, 0)
    assert settings[odd].timezone == "Asia/Kolkata"  # unknown zone -> default
    assert (settings[odd].contact_window_start, settings[odd].contact_window_end) == (
        time(9, 0), time(19, 0)  # a window outside the platform limits -> default
    )
    for row in settings.values():
        assert (row.default_language, row.default_credit_days, row.version) == ("en", 30, 1)
        assert (row.financial_year_start_month, row.contact_days_mask) == (4, 63)


def test_the_backfill_is_idempotent_over_a_round_trip(make_database):
    database = make_database(migrate=False)
    config = database.alembic_config()
    command.upgrade(config, "0010_auth_rls_functions")
    with system_session(engine=database.app_engine) as session:
        session.execute(text("INSERT INTO tenants (name, slug) VALUES ('Acme', 'acme-round')"))
    command.upgrade(config, "head")
    command.downgrade(config, "0010_auth_rls_functions")
    command.upgrade(config, "head")
    with database.owner_engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM tenant_settings")).scalar_one() == 1
        assert connection.execute(text("SELECT count(*) FROM tenant_profile")).scalar_one() == 1
