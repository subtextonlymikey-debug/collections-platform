"""Tenant isolation, proven against the RUNTIME role on a real PostgreSQL.

The tests deliberately write queries WITHOUT any ``WHERE tenant_id``: isolation must come from
the database (row level security), not from remembering to filter.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import IntegrityError, ProgrammingError

from app.auth.models import RefreshToken
from app.db import system_session, tenant_session
from app.models import (
    ApiKey,
    AuditLog,
    Base,
    CreditNote,
    Invoice,
    Party,
    PaymentAllocation,
    Tenant,
    User,
)

T = Base.metadata.tables
RLS_TABLES = sorted(
    name for name, table in T.items() if "tenant_id" in table.c and name != "webhook_events"
)
FINANCIAL_TABLES = ["parties", "invoices", "payments", "payment_allocations", "credit_notes"]


def _add_rows_missing_from_the_base_tenant(database, tenant) -> None:
    """Rows the shared tenant fixture lacks: API key, credit note, refresh token, allocation.

    These tests need one row in every table: an empty table would pass them for the wrong reason.
    """
    with tenant_session(tenant.id, engine=database.app_engine) as session:
        session.execute(
            insert(ApiKey).values(
                tenant_id=tenant.id, label="Agent", key_prefix=f"pfx_{uuid.uuid4().hex[:12]}",
                key_hash="hash",
            )
        )  # fmt: skip
        session.execute(
            insert(CreditNote).values(
                tenant_id=tenant.id, party_id=tenant.party_id, data_source_id=tenant.source_id,
                number="CN-1", amount=Decimal("5.00"), issued_on=date(2026, 1, 1),
            )
        )  # fmt: skip
        session.execute(
            insert(RefreshToken).values(
                tenant_id=tenant.id, user_id=tenant.user_id, family_id=uuid.uuid4(),
                token_hash=uuid.uuid4().hex * 2, expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )  # fmt: skip
        session.execute(
            insert(PaymentAllocation).values(
                tenant_id=tenant.id, payment_id=tenant.payment_id, invoice_id=tenant.invoice_id,
                amount=Decimal("1.00"),
            )
        )  # fmt: skip


@pytest.fixture
def tenant_a(tenant_a, migrated_db):
    _add_rows_missing_from_the_base_tenant(migrated_db, tenant_a)
    return tenant_a


@pytest.fixture
def tenant_b(tenant_b, migrated_db):
    _add_rows_missing_from_the_base_tenant(migrated_db, tenant_b)
    return tenant_b


def count(db, tenant, table) -> int:
    with tenant_session(tenant.id, engine=db.app_engine) as session:
        return session.execute(select(func.count()).select_from(T[table])).scalar_one()


def test_rls_covers_every_tenant_table_and_is_forced(migrated_db):
    with migrated_db.owner_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
                "WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'"
            )
        ).all()
    flags = {name: (enabled, forced) for name, enabled, forced in rows}
    for table in RLS_TABLES:
        assert flags[table] == (True, True), f"{table}: RLS must be enabled and FORCED"
    assert flags["webhook_events"] == (False, False)  # pre-tenant intake: grants only
    # tenants: RLS on so an UPDATE is limited to the tenant's own row; not forced, so the owner
    # role can still administer it (the runtime role is never the owner).
    assert flags["tenants"] == (True, False)


def test_runtime_role_is_not_privileged(migrated_db):
    with migrated_db.app_engine.connect() as connection:
        superuser, bypass, create_role, create_db = connection.execute(
            text(
                "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb "
                "FROM pg_roles WHERE rolname = current_user"
            )
        ).one()
        owned = connection.execute(
            text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public' "
                 "AND tableowner = current_user")
        ).scalar_one()
    assert (superuser, bypass, create_role, create_db) == (False, False, False, False)
    assert owned == 0, "the runtime role must not own tables (owners can change their own RLS)"


@pytest.mark.parametrize("table", RLS_TABLES)
def test_no_tenant_set_returns_zero_rows(migrated_db, tenant_a, tenant_b, table):
    assert count(migrated_db, tenant_a, table) > 0  # data exists, so zero is meaningful
    with system_session(engine=migrated_db.app_engine) as session:
        rows = session.execute(select(func.count()).select_from(T[table])).scalar_one()
    assert rows == 0


@pytest.mark.parametrize("table", RLS_TABLES)
def test_forgetting_the_where_clause_still_returns_only_own_rows(
    migrated_db, tenant_a, tenant_b, table
):
    for tenant in (tenant_a, tenant_b):
        with tenant_session(tenant.id, engine=migrated_db.app_engine) as session:
            seen = set(session.execute(select(T[table].c.tenant_id).distinct()).scalars())
        assert seen == {tenant.id}


def test_update_without_where_cannot_touch_another_tenant(migrated_db, tenant_a, tenant_b):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        result = session.execute(update(Invoice).values(promise_to_pay_date=date(2026, 3, 1)))
        assert result.rowcount == 1  # only tenant A's invoice
    with tenant_session(tenant_b.id, engine=migrated_db.app_engine) as session:
        assert session.execute(select(Invoice.promise_to_pay_date)).scalar_one() is None


def test_update_by_primary_key_of_another_tenants_row_changes_nothing(
    migrated_db, tenant_a, tenant_b
):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        result = session.execute(
            update(Party).where(Party.id == tenant_b.party_id).values(name="hijacked")
        )
        assert result.rowcount == 0
    with tenant_session(tenant_b.id, engine=migrated_db.app_engine) as session:
        assert session.execute(select(Party.name)).scalar_one() == "Party"


def test_delete_without_where_cannot_touch_another_tenant(migrated_db, tenant_a, tenant_b):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        session.execute(delete(RefreshToken))  # a user cannot be deleted while a token points at it
        assert session.execute(delete(User)).rowcount == 1  # only A's user
    assert count(migrated_db, tenant_a, "users") == 0
    assert count(migrated_db, tenant_b, "users") == 1


def test_cannot_insert_a_row_for_another_tenant(migrated_db, tenant_a, tenant_b):
    with pytest.raises(ProgrammingError) as error:  # RLS WITH CHECK violation
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            session.execute(
                insert(Party).values(
                    tenant_id=tenant_b.id, data_source_id=tenant_b.source_id, name="planted"
                )
            )
    assert "row-level security" in str(error.value)
    assert count(migrated_db, tenant_b, "parties") == 1


def test_cannot_move_a_row_to_another_tenant(migrated_db, tenant_a, tenant_b):
    with pytest.raises(ProgrammingError):
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            session.execute(update(Party).values(tenant_id=tenant_b.id))


def test_a_row_cannot_reference_another_tenants_row(migrated_db, tenant_a, tenant_b):
    """Foreign key checks bypass RLS, so the composite (tenant_id, id) keys must stop this."""
    with pytest.raises(IntegrityError) as error:
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            session.execute(
                insert(Invoice).values(
                    tenant_id=tenant_a.id, party_id=tenant_b.party_id,
                    data_source_id=tenant_a.source_id, invoice_number="X",
                    invoice_date=date(2026, 1, 1), due_date=date(2026, 2, 1),
                    original_amount=1, pending_amount=1,
                )
            )  # fmt: skip
    assert error.value.orig.diag.constraint_name == "fk_invoices_tenant_id_party_id_parties"


def test_tenant_setting_survives_a_commit_inside_the_session(migrated_db, tenant_a, tenant_b):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        session.execute(update(Invoice).values(promise_to_pay_date=date(2026, 3, 1)))
        session.commit()  # starts a new transaction: the tenant must be applied again
        assert session.execute(select(func.count()).select_from(Invoice)).scalar_one() == 1
        assert session.execute(select(Invoice.tenant_id)).scalar_one() == tenant_a.id


def test_tenant_setting_does_not_leak_to_the_next_user_of_a_connection(
    migrated_db, tenant_a
):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine):
        pass
    with system_session(engine=migrated_db.app_engine) as session:
        assert session.execute(select(func.count()).select_from(Invoice)).scalar_one() == 0
        leftover = session.execute(text("SELECT current_setting('app.tenant_id', true)"))
        assert leftover.scalar_one() in (None, "")


def test_tenant_session_rejects_ids_that_are_not_uuids(migrated_db):
    for bad in ("not-a-uuid", "1 OR 1=1", "", "'; DROP TABLE invoices; --"):
        with pytest.raises(ValueError):
            with tenant_session(bad, engine=migrated_db.app_engine):
                pass


# --- audit_log is append-only and financial data is never hard-deleted -------------------------


def test_audit_log_can_be_written_and_read(migrated_db, tenant_a):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        session.execute(
            insert(AuditLog).values(
                tenant_id=tenant_a.id, action="viewed", entity="invoice", ip="203.0.113.7",
                request_id=str(uuid.uuid4()),
            )
        )
    assert count(migrated_db, tenant_a, "audit_log") == 2


@pytest.mark.parametrize(
    "statement",
    [
        update(AuditLog).values(action="tampered"),
        delete(AuditLog),
        text("TRUNCATE audit_log"),
    ],
    ids=["update", "delete", "truncate"],
)
def test_audit_log_cannot_be_changed_by_the_application_role(migrated_db, tenant_a, statement):
    with pytest.raises(ProgrammingError) as error:
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            session.execute(statement)
    assert "permission denied" in str(error.value)
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        assert session.execute(select(AuditLog.action)).scalar_one() == "created"


@pytest.mark.parametrize("table", FINANCIAL_TABLES)
def test_financial_tables_cannot_be_hard_deleted(migrated_db, tenant_a, table):
    with pytest.raises(ProgrammingError) as error:
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            session.execute(delete(T[table]))
    assert "permission denied" in str(error.value)


def test_webhook_events_are_insert_only_apart_from_resolution_columns(migrated_db, tenant_a):
    with system_session(engine=migrated_db.app_engine) as session:
        session.execute(
            text("INSERT INTO webhook_events (source, event_id, payload) "
                 "VALUES ('razorpay', :e, '{}')"),
            {"e": uuid.uuid4().hex},
        )
        session.execute(
            text("UPDATE webhook_events SET tenant_id = :t, processed_at = now() "
                 "WHERE tenant_id IS NULL"),
            {"t": tenant_a.id},
        )
    with pytest.raises(ProgrammingError):
        with system_session(engine=migrated_db.app_engine) as session:
            session.execute(text("UPDATE webhook_events SET payload = '{}'"))
    with pytest.raises(ProgrammingError):
        with system_session(engine=migrated_db.app_engine) as session:
            session.execute(text("DELETE FROM webhook_events"))


# --- tenants: a tenant can only change its own row ------------------------------------------


def tenant_name(db, tenant) -> str:
    with system_session(engine=db.app_engine) as session:
        return session.execute(select(Tenant.name).where(Tenant.id == tenant.id)).scalar_one()


def test_update_of_another_tenants_row_in_tenants_changes_nothing(migrated_db, tenant_a, tenant_b):
    before = tenant_name(migrated_db, tenant_b)
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        hijack = update(Tenant).where(Tenant.id == tenant_b.id).values(name="pwned")
        result = session.execute(hijack)
        assert result.rowcount == 0
    assert tenant_name(migrated_db, tenant_b) == before


def test_update_without_where_on_tenants_only_touches_the_current_tenant(
    migrated_db, tenant_a, tenant_b
):
    before_b = tenant_name(migrated_db, tenant_b)
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        assert session.execute(update(Tenant).values(name="renamed by A")).rowcount == 1
    assert tenant_name(migrated_db, tenant_a) == "renamed by A"
    assert tenant_name(migrated_db, tenant_b) == before_b


def test_update_of_tenants_with_no_tenant_set_changes_nothing(migrated_db, tenant_a):
    before = tenant_name(migrated_db, tenant_a)
    with system_session(engine=migrated_db.app_engine) as session:
        assert session.execute(update(Tenant).values(name="no tenant")).rowcount == 0
    assert tenant_name(migrated_db, tenant_a) == before


def test_a_tenant_cannot_hand_its_row_to_another_id(migrated_db, tenant_a, tenant_b):
    with pytest.raises(ProgrammingError) as error:
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            session.execute(update(Tenant).where(Tenant.id == tenant_a.id).values(id=tenant_b.id))
    assert "row-level security" in str(error.value)


def test_tenants_cannot_be_deleted_and_can_still_be_created_and_listed(migrated_db, tenant_a):
    with pytest.raises(ProgrammingError):
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            session.execute(delete(Tenant))
    with system_session(engine=migrated_db.app_engine) as session:  # sign-up path still works
        session.execute(insert(Tenant).values(name="New", slug=f"n-{uuid.uuid4().hex[:8]}"))
        assert session.execute(select(func.count()).select_from(Tenant)).scalar_one() >= 2
