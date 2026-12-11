"""Migrations on a real PostgreSQL: upgrade / downgrade / upgrade, models == migrations."""

from __future__ import annotations

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from app.models import Base

EXPECTED_TABLES = {table.name for table in Base.metadata.sorted_tables}
CUSTOM_FUNCTIONS = {
    "set_updated_at",
    "app_current_tenant",
    "enforce_allocation_total",
    "enforce_payment_covers_allocations",
    "bump_version",
    "enforce_holiday_limit",
}


def _tables(database) -> set[str]:
    return set(inspect(database.owner_engine).get_table_names()) - {"alembic_version"}


def _functions(database) -> set[str]:
    with database.owner_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public'"
            )
        )
        return {row[0] for row in rows}


def test_upgrade_downgrade_upgrade(make_database):
    database = make_database(migrate=False)
    config = database.alembic_config()

    command.upgrade(config, "head")
    assert _tables(database) == EXPECTED_TABLES
    assert _functions(database) >= CUSTOM_FUNCTIONS
    print("upgrade ok:", sorted(_tables(database)))

    command.downgrade(config, "base")
    assert _tables(database) == set()
    assert not (CUSTOM_FUNCTIONS & _functions(database))
    print("downgrade ok: no tables, no functions left")

    command.upgrade(config, "head")
    assert _tables(database) == EXPECTED_TABLES
    print("upgrade again ok:", len(EXPECTED_TABLES), "tables")


def test_upgrade_is_repeatable_when_already_at_head(migrated_db):
    """Running `alembic upgrade head` twice must change nothing (and not fail on the role)."""
    migrated_db.migrate()
    assert _tables(migrated_db) == EXPECTED_TABLES


def test_models_match_migrations(migrated_db):
    """Same check as `alembic check` in CI: autogenerate must find no difference."""
    with migrated_db.owner_engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        differences = compare_metadata(context, Base.metadata)
    assert differences == []


def _catalog(engine) -> dict[str, list]:
    """Everything about the tables that Alembic autogenerate does NOT compare: CHECK bodies,
    constraint and index names/definitions, server defaults. PostgreSQL normalises all of them,
    so equal text means equal schema."""
    queries = {
        "columns": (
            "SELECT table_name, column_name, data_type, is_nullable, column_default, "
            "numeric_precision, numeric_scale FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name <> 'alembic_version'"
        ),
        "constraints": (
            "SELECT t.relname, c.conname, pg_get_constraintdef(c.oid) FROM pg_constraint c "
            "JOIN pg_class t ON t.oid = c.conrelid JOIN pg_namespace n ON n.oid = t.relnamespace "
            "WHERE n.nspname = 'public' AND t.relname <> 'alembic_version' "
            "AND c.contype IN ('p', 'u', 'f', 'c')"
        ),
        "indexes": (
            "SELECT tablename, indexname, indexdef FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
        ),
    }
    with engine.connect() as connection:
        return {
            name: sorted(tuple(row) for row in connection.execute(text(sql)))
            for name, sql in queries.items()
        }


def test_migrations_build_the_same_schema_as_the_models(migrated_db, make_database):
    """Build a second database straight from the models (create_all) and compare catalogs."""
    from_models = make_database(migrate=False)
    Base.metadata.create_all(from_models.owner_engine)

    migrated = _catalog(migrated_db.owner_engine)
    modelled = _catalog(from_models.owner_engine)
    for part in ("columns", "constraints", "indexes"):
        assert migrated[part] == modelled[part], part


def test_updated_at_trigger_exists_for_every_table_with_updated_at(migrated_db):
    wanted = {
        f"trg_{table.name}_set_updated_at"
        for table in Base.metadata.sorted_tables
        if "updated_at" in table.c
    }
    with migrated_db.owner_engine.connect() as connection:
        found = {
            row[0]
            for row in connection.execute(
                text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")
            )
        }
    assert wanted <= found
    assert "trg_audit_log_set_updated_at" not in found  # append-only: no updated_at
