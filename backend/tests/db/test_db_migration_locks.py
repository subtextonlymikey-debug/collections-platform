"""Migrations use lock_timeout: they fail fast instead of blocking production traffic."""

from __future__ import annotations

import time

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

LOCK_TIMEOUT_MS = 500


def current_revision(database) -> str | None:
    with database.owner_engine.connect() as connection:
        return connection.execute(text("SELECT version_num FROM alembic_version")).scalar()


def test_migration_fails_fast_when_a_table_is_locked_and_changes_nothing(make_database):
    database = make_database(migrate=False)
    config = database.alembic_config()
    config.attributes["lock_timeout_ms"] = LOCK_TIMEOUT_MS
    command.upgrade(config, "0007_indexes")  # the next migration (0008) alters `tenants`

    # A long-running transaction, like a slow report, holds a lock on tenants.
    with database.owner_engine.connect() as blocker:
        blocker.execute(text("LOCK TABLE tenants IN ACCESS SHARE MODE"))
        started = time.monotonic()
        with pytest.raises(OperationalError) as error:
            command.upgrade(config, "head")
        elapsed = time.monotonic() - started
        blocker.rollback()

    assert error.value.orig.sqlstate == "55P03"  # lock_not_available
    assert elapsed < 10, f"waited {elapsed:.1f}s: the migration should give up after ~0.5s"
    assert current_revision(database) == "0007_indexes"  # rolled back completely

    command.upgrade(config, "head")  # once the lock is gone it applies normally
    assert current_revision(database) == ScriptDirectory.from_config(config).get_current_head()


def test_the_blocking_lock_really_blocks_that_ddl_statement(make_database):
    """Control: the lock held in the previous test does block this DDL, so that test fails fast
    because of lock_timeout and for no other reason."""
    database = make_database(migrate=False)
    config = database.alembic_config()
    command.upgrade(config, "0007_indexes")

    with database.owner_engine.connect() as blocker:
        blocker.execute(text("LOCK TABLE tenants IN ACCESS SHARE MODE"))
        probe = database.owner_engine.connect()
        try:
            probe.execute(text("SET lock_timeout = '300ms'"))
            with pytest.raises(OperationalError) as error:
                probe.execute(text("ALTER TABLE tenants ENABLE ROW LEVEL SECURITY"))
            assert error.value.orig.sqlstate == "55P03"
        finally:
            probe.close()
        blocker.rollback()
