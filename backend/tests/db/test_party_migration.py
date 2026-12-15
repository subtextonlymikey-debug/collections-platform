"""Migration 0014_party_manager on a database that already holds data, and its lock behaviour."""

from __future__ import annotations

import time
import uuid

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

LOCK_TIMEOUT_MS = 500


def seed_parties(database) -> dict[str, uuid.UUID]:
    """Three parties at revision 0013: a free-text consent source, a source that is already on
    the new list, and no consent at all. (The owner role is a superuser in CI.)"""
    tenant, source = uuid.uuid4(), uuid.uuid4()
    ids = {name: uuid.uuid4() for name in ("free_text", "listed", "none")}
    with database.owner_engine.begin() as connection:
        connection.execute(
            text("INSERT INTO tenants (id, name, slug) VALUES (:t, 'T', :s)"),
            {"t": tenant, "s": f"t-{tenant.hex[:8]}"},
        )
        connection.execute(
            text("INSERT INTO data_sources (id, tenant_id, kind, name) "
                 "VALUES (:i, :t, 'manual', 'M')"),
            {"i": source, "t": tenant},
        )
        for name, (opted, label) in {
            "free_text": (True, "paper form 2019"),
            "listed": (True, "signed_form"),
            "none": (False, None),
        }.items():
            connection.execute(
                text(
                    "INSERT INTO parties (id, tenant_id, data_source_id, name, phone_e164, "
                    "whatsapp_opt_in, opt_in_source, opt_in_at) VALUES (:i, :t, :s, :n, "
                    "'+919876543210', :o, :l, CASE WHEN :o THEN now() END)"
                ),
                {"i": ids[name], "t": tenant, "s": source, "n": name, "o": opted, "l": label},
            )
    return ids


def test_upgrade_over_existing_parties_keeps_every_row_and_never_invents_consent(make_database):
    database = make_database(migrate=False)
    config = database.alembic_config()
    command.upgrade(config, "0013_ingest_layer")
    ids = seed_parties(database)

    command.upgrade(config, "head")

    with database.owner_engine.connect() as connection:
        rows = {
            r.name: r
            for r in connection.execute(
                text("SELECT name, version, whatsapp_opt_in, opt_in_source, opt_in_phone, "
                     "merged_into_id FROM parties")
            )
        }
        flags = connection.execute(
            text("SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                 "WHERE relname = 'parties'")
        ).one()
        triggers = connection.execute(
            text("SELECT count(*) FROM pg_trigger WHERE tgname = 'trg_parties_bump_version'")
        ).scalar_one()
    assert set(rows) == set(ids)  # nothing lost
    assert rows["free_text"].opt_in_source == "legacy_unverified"  # relabelled, not invented
    assert rows["free_text"].whatsapp_opt_in is True
    assert rows["listed"].opt_in_source == "signed_form"
    assert rows["none"].opt_in_source is None and rows["none"].whatsapp_opt_in is False
    assert all(r.version == 1 and r.opt_in_phone is None and r.merged_into_id is None
               for r in rows.values())  # fmt: skip
    assert tuple(flags) == (True, True)  # row level security is back to FORCE
    assert triggers == 1
    with database.owner_engine.begin() as connection:
        connection.execute(text("UPDATE parties SET notes = 'x' WHERE name = 'none'"))
        version = connection.execute(
            text("SELECT version FROM parties WHERE name = 'none'")
        ).scalar_one()
    assert version == 2  # the trigger is live


def test_downgrade_and_upgrade_again_keeps_the_rows(make_database):
    database = make_database(migrate=False)
    config = database.alembic_config()
    command.upgrade(config, "0013_ingest_layer")
    seed_parties(database)
    command.upgrade(config, "head")
    command.downgrade(config, "0013_ingest_layer")
    with database.owner_engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM parties")).scalar_one() == 3
        columns = {
            r[0]
            for r in connection.execute(
                text("SELECT column_name FROM information_schema.columns "
                     "WHERE table_name = 'parties'")
            )
        }
    assert not columns & {"version", "opt_in_phone", "merged_into_id"}
    command.upgrade(config, "head")


def test_the_migration_gives_up_fast_when_parties_is_locked(make_database):
    database = make_database(migrate=False)
    config = database.alembic_config()
    config.attributes["lock_timeout_ms"] = LOCK_TIMEOUT_MS
    command.upgrade(config, "0013_ingest_layer")
    with database.owner_engine.connect() as blocker:
        blocker.execute(text("LOCK TABLE parties IN ACCESS SHARE MODE"))
        started = time.monotonic()
        with pytest.raises(OperationalError) as error:
            command.upgrade(config, "head")
        elapsed = time.monotonic() - started
        blocker.rollback()
    assert error.value.orig.sqlstate == "55P03"
    assert elapsed < 10
    with database.owner_engine.connect() as connection:
        revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
        forced = connection.execute(
            text("SELECT relforcerowsecurity FROM pg_class WHERE relname = 'parties'")
        ).scalar_one()
    assert revision == "0013_ingest_layer" and forced is True  # rolled back completely
    command.upgrade(config, "head")
