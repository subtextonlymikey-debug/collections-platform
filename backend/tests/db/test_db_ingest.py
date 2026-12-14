"""ingest_batch against a real PostgreSQL."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import func, insert, select, text, update

from app.db import tenant_session
from app.ingest import service
from app.ingest.service import BatchTooLarge, IngestFailed, UnknownDataSource, ingest_batch
from app.models import AuditLog, DataSource, Invoice, Party, Payment, PaymentAllocation, SyncRun
from app.tenants.validation import gstin_check_character

GSTIN = "27AAAAA0000A1Z" + gstin_check_character("27AAAAA0000A1Z")


def party(sid="P1", **extra):
    return {"type": "party", "source_id": sid, "name": "Sample Traders", **extra}


def invoice(sid="I1", pid="P1", **extra):
    return {
        "type": "invoice", "source_id": sid, "party_source_id": pid, "invoice_number": sid,
        "invoice_date": "2026-11-01", "due_date": "2026-12-01", "original_amount": "100.00",
        "pending_amount": "100.00", "status": "open", **extra,
    }  # fmt: skip


def payment(sid="R1", **extra):
    return {
        "type": "payment", "source_id": sid, "party_source_id": "P1", "amount": "60.00",
        "method": "upi", "received_at": "2026-11-15T10:00:00+05:30", **extra,
    }  # fmt: skip


def allocation(sid="A1", **extra):
    return {
        "type": "allocation", "source_id": sid, "payment_source_id": "R1",
        "invoice_source_id": "I1", "amount": "60.00", **extra,
    }  # fmt: skip


def run(db, t, batch, source=None, **kwargs):
    return ingest_batch(t.id, source or t.source_id, batch, engine=db.app_engine, **kwargs)


def fetch(db, t, query):
    with tenant_session(t.id, engine=db.app_engine) as session:
        return session.execute(query).scalars().all()


def change(db, t, statement):
    with tenant_session(t.id, engine=db.app_engine) as session:
        session.execute(statement)


def counts(result):
    return (result.created, result.updated, result.unchanged, result.rejected)


def test_twice_then_one_change(migrated_db, tenant_a):
    batch = [party(), invoice(), payment(), allocation()]
    assert counts(run(migrated_db, tenant_a, batch)) == (4, 0, 0, 0)
    assert counts(run(migrated_db, tenant_a, batch)) == (0, 0, 4, 0)
    batch[1] = invoice(pending_amount="40.00", status="partial")
    assert counts(run(migrated_db, tenant_a, batch)) == (0, 1, 3, 0)


def test_platform_fields_and_dispute_survive(migrated_db, tenant_a):
    run(migrated_db, tenant_a, [party(), invoice()])
    stamp = datetime(2026, 12, 1, tzinfo=UTC)
    change(migrated_db, tenant_a, update(Party).where(Party.source_id == "P1").values(
        whatsapp_opt_in=True, opt_in_source="form", opt_in_at=stamp, do_not_remind=True,
        notes="keep", tags=["vip"], language="hi"))  # fmt: skip
    change(migrated_db, tenant_a, update(Invoice).where(Invoice.source_id == "I1").values(
        status="disputed", promise_to_pay_date=stamp.date()))  # fmt: skip
    run(migrated_db, tenant_a, [party(name="New Name"), invoice(pending_amount="90.00")])
    [p] = fetch(migrated_db, tenant_a, select(Party).where(Party.source_id == "P1"))
    assert (p.name, p.whatsapp_opt_in, p.do_not_remind, p.notes, p.tags, p.language) == (
        "New Name", True, True, "keep", ["vip"], "hi")  # fmt: skip
    [i] = fetch(migrated_db, tenant_a, select(Invoice).where(Invoice.source_id == "I1"))
    assert (i.status, i.pending_amount, i.promise_to_pay_date) == (
        "disputed", Decimal("90.00"), stamp.date())  # fmt: skip
    report = run(migrated_db, tenant_a, [invoice(pending_amount="0", status="paid")])
    assert [w["code"] for w in report.warnings] == ["dispute_overridden_by_source"]


def test_import_cannot_set_opt_in(migrated_db, tenant_a):
    report = run(migrated_db, tenant_a, [party(whatsapp_opt_in=True)])
    assert report.errors[0]["code"] == "platform_owned_field"
    run(migrated_db, tenant_a, [party()])
    [p] = fetch(migrated_db, tenant_a, select(Party).where(Party.source_id == "P1"))
    assert p.whatsapp_opt_in is False


def test_soft_deleted_is_not_resurrected(migrated_db, tenant_a):
    run(migrated_db, tenant_a, [party()])
    change(migrated_db, tenant_a, update(Party).where(Party.source_id == "P1").values(
        deleted_at=func.now()))  # fmt: skip
    report = run(migrated_db, tenant_a, [party(name="Changed")])
    assert counts(report) == (0, 0, 1, 0)
    assert report.warnings[0]["code"] == "soft_deleted"


def test_same_source_id_in_two_tenants_and_sources(migrated_db, tenant_a, tenant_b):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        other = session.execute(
            insert(DataSource)
            .values(tenant_id=tenant_a.id, kind="csv", name="Second")
            .returning(DataSource.id)
        ).scalar_one()
    for tenant, source in ((tenant_a, None), (tenant_a, other), (tenant_b, None)):
        assert counts(run(migrated_db, tenant, [party()], source)) == (1, 0, 0, 0)


def test_another_tenants_data_source_is_refused(migrated_db, tenant_a, tenant_b):
    with pytest.raises(UnknownDataSource):
        run(migrated_db, tenant_b, [party()], tenant_a.source_id)
    assert fetch(migrated_db, tenant_a, select(Party).where(Party.source_id == "P1")) == []


def test_unknown_references(migrated_db, tenant_a):
    report = run(migrated_db, tenant_a, [invoice(pid="nobody"), allocation()])
    assert [e["code"] for e in report.errors] == ["unknown_party", "unknown_payment"]


def test_database_failure_isolates_one_record(migrated_db, tenant_a):
    change(migrated_db, tenant_a, insert(Payment).values(
        tenant_id=tenant_a.id, party_id=tenant_a.party_id, amount=Decimal("1.00"), method="upi",
        source="import", external_id="TAKEN", received_at=func.now()))  # fmt: skip
    report = run(migrated_db, tenant_a,
                 [party(), payment("R1", external_id="TAKEN"), payment("R2")])  # fmt: skip
    assert counts(report) == (2, 0, 0, 1)
    assert report.errors == [{"row": 1, "source_id": "R1", "code": "duplicate_external_id"}]


def test_allocation_cannot_exceed_payment(migrated_db, tenant_a):
    report = run(migrated_db, tenant_a,
                 [party(), invoice(), payment(), allocation(amount="60.01")])  # fmt: skip
    assert report.errors[0]["code"] == "allocation_exceeds_payment"
    assert fetch(migrated_db, tenant_a, select(PaymentAllocation)) == []


def test_replay_returns_original_and_writes_nothing(migrated_db, tenant_a):
    first = run(migrated_db, tenant_a, [party()], batch_id="B1")
    runs = fetch(migrated_db, tenant_a, select(SyncRun.id))
    again = run(migrated_db, tenant_a, [party(name="Other")], batch_id="B1")
    assert again == first
    assert fetch(migrated_db, tenant_a, select(SyncRun.id)) == runs
    names = fetch(migrated_db, tenant_a, select(Party.name).where(Party.source_id == "P1"))
    assert names == ["Sample Traders"]


def test_crash_leaves_run_failed_and_retry_works(migrated_db, tenant_a, monkeypatch):
    def boom(*args):
        raise RuntimeError("secret 9876543210")

    with monkeypatch.context() as patch:
        patch.setattr(service, "_write_chunk", boom)
        with pytest.raises(IngestFailed) as error:
            run(migrated_db, tenant_a, [party()], batch_id="B2")
    assert "9876543210" not in str(error.value)
    assert error.value.__context__ is None
    statuses = fetch(migrated_db, tenant_a, select(SyncRun.status))
    assert "failed" in statuses
    assert counts(run(migrated_db, tenant_a, [party()], batch_id="B2")) == (1, 0, 0, 0)


def test_too_large_writes_nothing(migrated_db, tenant_a):
    before = fetch(migrated_db, tenant_a, select(SyncRun.id))
    with pytest.raises(BatchTooLarge):
        run(migrated_db, tenant_a, [party(str(i)) for i in range(5001)])
    assert fetch(migrated_db, tenant_a, select(SyncRun.id)) == before


def test_concurrent_overlapping_batches(migrated_db, tenant_a):
    batch = [party(f"P{i}") for i in range(1200)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run, migrated_db, tenant_a, items)
                   for items in (batch, batch[::-1])]  # fmt: skip
        results = [f.result(timeout=120) for f in futures]
    assert sorted(counts(r) for r in results) == [(0, 0, 1200, 0), (1200, 0, 0, 0)]
    stored = fetch(migrated_db, tenant_a,
                   select(func.count()).select_from(Party).where(Party.source_id.is_not(None)))
    assert stored == [1200]


def test_one_audit_event_and_no_personal_data_in_logs(migrated_db, tenant_a, caplog):
    secrets = ["9876543210", "person@example.com", GSTIN, "Secretname"]
    batch = [
        party(name=secrets[3], phone=secrets[0], email=secrets[1], gstin=secrets[2]),
        party("P2", phone="12345", name=secrets[3]),
    ]
    with caplog.at_level(logging.INFO):
        report = run(migrated_db, tenant_a, batch)
    assert counts(report) == (1, 0, 0, 1)
    events = fetch(migrated_db, tenant_a,
                   select(AuditLog).where(AuditLog.action == "ingest.batch"))  # fmt: skip
    assert len(events) == 1
    dump = caplog.text + repr([r.__dict__ for r in caplog.records]) + repr(report)
    dump += repr(events[0].after)
    dump += repr(fetch(migrated_db, tenant_a, select(SyncRun.error)))
    for secret in secrets:
        assert secret not in dump


def test_migration_is_safe_with_data_present(make_database):
    database = make_database(migrate=False)
    command_config = database.alembic_config()
    from alembic import command

    command.upgrade(command_config, "0012_security_layer")
    with database.owner_engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO tenants (id, name, slug) VALUES "
            "('00000000-0000-0000-0000-000000000001', 'T', 'old-tenant')"))  # fmt: skip
        connection.execute(text(
            "INSERT INTO data_sources (tenant_id, kind, name) VALUES "
            "('00000000-0000-0000-0000-000000000001', 'manual', 'M')"))  # fmt: skip
        connection.execute(text(
            "INSERT INTO sync_runs (tenant_id, data_source_id) "
            "SELECT tenant_id, id FROM data_sources"))  # fmt: skip
    command.upgrade(command_config, "head")
    with database.owner_engine.connect() as connection:
        row = connection.execute(text("SELECT created_count, snapshot FROM sync_runs")).one()
    assert tuple(row) == (0, False)
