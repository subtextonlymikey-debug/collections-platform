"""Migrations must also work on a database that already holds data, not only on an empty one."""

from __future__ import annotations

import pytest
from alembic import command
from sqlalchemy import text

from app import seed


def row_counts(database) -> dict[str, int]:
    """Counts through the owner connection (a superuser in CI, so RLS does not hide rows).
    The table names are a fixed constant, not user input."""
    queries = {
        "tenants": "SELECT count(*) FROM tenants",
        "users": "SELECT count(*) FROM users",
        "data_sources": "SELECT count(*) FROM data_sources",
        "parties": "SELECT count(*) FROM parties",
        "invoices": "SELECT count(*) FROM invoices",
        "payments": "SELECT count(*) FROM payments",
        "payment_allocations": "SELECT count(*) FROM payment_allocations",
    }
    with database.owner_engine.connect() as connection:
        return {name: connection.execute(text(sql)).scalar_one() for name, sql in queries.items()}


def money_fingerprint(database) -> tuple:
    with database.owner_engine.connect() as connection:
        return connection.execute(
            text("SELECT sum(original_amount), sum(pending_amount), count(DISTINCT status) "
                 "FROM invoices")
        ).one()


def test_upgrade_over_existing_data_adds_indexes_and_tenant_rls_without_losing_rows(
    make_database,
):
    """Seed at revision 0006 (tables and RLS exist, newer migrations do not), then upgrade."""
    database = make_database(migrate=False)
    config = database.alembic_config()
    command.upgrade(config, "0006_rls_roles")
    seed.seed(database.app_engine, with_tenant_config=False)
    before = row_counts(database)
    fingerprint = money_fingerprint(database)
    assert before["invoices"] > 500  # two tenants of ~296 invoices: real data is present

    command.upgrade(config, "head")  # builds the indexes and tenants RLS over populated tables

    assert row_counts(database) == before
    assert money_fingerprint(database) == fingerprint
    assert seed.summary(database.app_engine)  # runtime role still sees its data


def test_downgrade_one_step_then_upgrade_with_data(make_database):
    database = make_database()
    seed.seed(database.app_engine)
    before = row_counts(database)
    summary = seed.summary(database.app_engine)
    config = database.alembic_config()

    command.downgrade(config, "-1")  # the newest migration
    assert row_counts(database) == before
    command.upgrade(config, "head")

    assert row_counts(database) == before
    assert seed.summary(database.app_engine) == summary


def test_downgrade_through_rls_and_indexes_keeps_every_row(make_database):
    """Back to just after the tables were created (0005), with data, and forward again."""
    database = make_database()
    seed.seed(database.app_engine)
    before = row_counts(database)
    summary = seed.summary(database.app_engine)
    config = database.alembic_config()

    command.downgrade(config, "0005_operations")  # removes tenants RLS, RLS, grants, indexes
    assert row_counts(database) == before
    command.upgrade(config, "head")

    assert row_counts(database) == before
    assert seed.summary(database.app_engine) == summary
    assert seed.main(environment="local", engine=database.app_engine) == 0  # still idempotent
    assert row_counts(database) == before


@pytest.mark.parametrize("rerun", [1, 2])
def test_seed_after_a_round_trip_creates_nothing_new(make_database, rerun):
    database = make_database()
    seed.seed(database.app_engine)
    before = row_counts(database)
    config = database.alembic_config()
    command.downgrade(config, "0006_rls_roles")
    command.upgrade(config, "head")
    for _ in range(rerun):
        seed.seed(database.app_engine)
    assert row_counts(database) == before
