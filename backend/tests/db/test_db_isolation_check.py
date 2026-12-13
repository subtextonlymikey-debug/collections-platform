"""The startup tenant isolation check against real roles and tables."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.security.isolation import check_isolation


def test_the_real_runtime_role_and_schema_pass(migrated_db):
    report = check_isolation(migrated_db.app_engine)
    assert report.ok, report.problems
    assert report.tables_checked >= 10
    assert report.public() == {"ok": True, "problems": 0, "tables_checked": report.tables_checked}


def test_webhook_events_is_the_only_exempt_table(migrated_db):
    """It has a tenant_id but, by design, no row level security; the check must not flag it."""
    with migrated_db.owner_engine.connect() as connection:
        flags = connection.execute(
            text("SELECT relrowsecurity FROM pg_class WHERE relname = 'webhook_events'")
        ).scalar_one()
    assert flags is False
    assert check_isolation(migrated_db.app_engine).ok


def test_a_superuser_role_is_refused(migrated_db):
    with migrated_db.owner_engine.connect() as connection:
        is_super = connection.execute(
            text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        ).scalar_one()
    if not is_super:
        pytest.skip("the test owner role is not a superuser")
    report = check_isolation(migrated_db.owner_engine)  # deliberately the wrong role
    assert report.ok is False
    assert any("superuser" in problem for problem in report.problems)


def test_a_bypassrls_role_is_refused(migrated_db):
    name = f"p5_bypass_{uuid.uuid4().hex[:8]}"
    password = uuid.uuid4().hex
    with migrated_db.owner_engine.connect() as connection:
        connection.execute(text(f'CREATE ROLE "{name}" LOGIN BYPASSRLS PASSWORD \'{password}\''))
        connection.commit()
    try:
        url = make_url(migrated_db.app_url).set(username=name, password=password)
        engine = create_engine(url.render_as_string(hide_password=False))
        try:
            report = check_isolation(engine)
        finally:
            engine.dispose()
    finally:
        with migrated_db.owner_engine.connect() as connection:
            connection.execute(text(f'DROP ROLE IF EXISTS "{name}"'))
            connection.commit()
    assert report.ok is False
    assert any("BYPASSRLS" in problem for problem in report.problems)


def test_an_unprotected_table_with_a_tenant_id_is_refused(make_database):
    database = make_database()
    with database.owner_engine.connect() as connection:
        connection.execute(text("CREATE TABLE leaky_open (id int, tenant_id uuid)"))
        connection.execute(text("CREATE TABLE leaky_not_forced (id int, tenant_id uuid)"))
        connection.execute(text("ALTER TABLE leaky_not_forced ENABLE ROW LEVEL SECURITY"))
        connection.execute(text(
            "CREATE POLICY p ON leaky_not_forced USING (tenant_id = app_current_tenant())"
        ))
        connection.execute(text("CREATE TABLE leaky_no_policy (id int, tenant_id uuid)"))
        connection.execute(text("ALTER TABLE leaky_no_policy ENABLE ROW LEVEL SECURITY"))
        connection.execute(text("ALTER TABLE leaky_no_policy FORCE ROW LEVEL SECURITY"))
        connection.execute(text("CREATE TABLE harmless_global (id int)"))  # no tenant_id: fine
        connection.commit()
    report = check_isolation(database.app_engine)
    assert report.ok is False
    text_of_problems = " | ".join(report.problems)
    assert "leaky_open" in text_of_problems and "not enabled" in text_of_problems
    assert "leaky_not_forced" in text_of_problems and "not FORCED" in text_of_problems
    assert "leaky_no_policy" in text_of_problems
    assert "no row level security policy" in text_of_problems
    assert "harmless_global" not in text_of_problems
    assert "webhook_events" not in text_of_problems


def test_an_empty_database_without_tables_passes_the_table_part(make_database):
    database = make_database(migrate=False)
    with database.owner_engine.connect() as connection:
        connection.execute(text("CREATE TABLE plain (id int)"))
        connection.commit()
    report = check_isolation(database.owner_engine)
    assert report.tables_checked == 0
