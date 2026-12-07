"""Total allocated per payment never exceeds the payment amount: code guard + database backstop."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import IntegrityError

from app.db import tenant_session
from app.ledger_guard import AllocationExceedsPayment, allocate_to_invoice
from app.models import Invoice, Payment, PaymentAllocation


def new_invoice(session, tenant) -> uuid.UUID:
    invoice_id = uuid.uuid4()
    session.execute(
        insert(Invoice).values(
            id=invoice_id, tenant_id=tenant.id, party_id=tenant.party_id,
            data_source_id=tenant.source_id, invoice_number=invoice_id.hex[:8],
            invoice_date=date(2026, 1, 1), due_date=date(2026, 2, 1),
            original_amount=Decimal("100.00"), pending_amount=Decimal("100.00"),
        )
    )  # fmt: skip
    return invoice_id


def allocated(db, tenant) -> Decimal:
    with tenant_session(tenant.id, engine=db.app_engine) as session:
        return session.execute(
            select(func.coalesce(func.sum(PaymentAllocation.amount), 0))
        ).scalar_one()


def test_code_guard_allows_up_to_the_payment_amount(migrated_db, tenant_a):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        second = new_invoice(session, tenant_a)
        allocate_to_invoice(
            session, payment_id=tenant_a.payment_id, invoice_id=tenant_a.invoice_id,
            amount=Decimal("60.00"),
        )
        allocate_to_invoice(
            session, payment_id=tenant_a.payment_id, invoice_id=second, amount=Decimal("40.00")
        )
    assert allocated(migrated_db, tenant_a) == Decimal("100.00")


def test_code_guard_rejects_going_over(migrated_db, tenant_a):
    with pytest.raises(AllocationExceedsPayment):
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            second = new_invoice(session, tenant_a)
            allocate_to_invoice(
                session, payment_id=tenant_a.payment_id, invoice_id=tenant_a.invoice_id,
                amount=Decimal("60.00"),
            )
            allocate_to_invoice(
                session, payment_id=tenant_a.payment_id, invoice_id=second, amount=Decimal("40.01")
            )
    assert allocated(migrated_db, tenant_a) == Decimal("0")  # whole transaction rolled back


def test_code_guard_rejects_float_and_non_positive(migrated_db, tenant_a):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        cases = ((0.5, TypeError), (Decimal("0"), ValueError), (Decimal("-1"), ValueError))
        for bad, error in cases:
            with pytest.raises(error):
                allocate_to_invoice(
                    session, payment_id=tenant_a.payment_id, invoice_id=tenant_a.invoice_id,
                    amount=bad,
                )


def test_database_rejects_over_allocation_even_without_the_guard(migrated_db, tenant_a):
    """Raw insert that skips app code: the deferred trigger refuses it at COMMIT."""
    with pytest.raises(IntegrityError) as error:
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            session.execute(
                insert(PaymentAllocation).values(
                    tenant_id=tenant_a.id, payment_id=tenant_a.payment_id,
                    invoice_id=tenant_a.invoice_id, amount=Decimal("100.01"),
                )
            )
    assert error.value.orig.sqlstate == "23514"
    assert "exceed" in str(error.value.orig)
    assert allocated(migrated_db, tenant_a) == Decimal("0")


def test_same_payment_and_invoice_cannot_be_allocated_twice(migrated_db, tenant_a):
    with pytest.raises(IntegrityError):
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            for _ in range(2):
                session.execute(
                    insert(PaymentAllocation).values(
                        tenant_id=tenant_a.id, payment_id=tenant_a.payment_id,
                        invoice_id=tenant_a.invoice_id, amount=Decimal("1.00"),
                    )
                )


def test_two_concurrent_transactions_cannot_together_exceed_the_payment(migrated_db, tenant_a):
    """Both see 'room for 60' while uncommitted; the second COMMIT must still fail."""
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        second = new_invoice(session, tenant_a)
    engine = migrated_db.app_engine
    with engine.connect() as first_tx, engine.connect() as second_tx:
        for connection, invoice_id in ((first_tx, tenant_a.invoice_id), (second_tx, second)):
            connection.execute(
                text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant_a.id)}
            )
            connection.execute(
                insert(PaymentAllocation).values(
                    tenant_id=tenant_a.id, payment_id=tenant_a.payment_id,
                    invoice_id=invoice_id, amount=Decimal("60.00"),
                )
            )  # fmt: skip
        first_tx.commit()  # 60 of 100: fine
        with pytest.raises(IntegrityError) as error:
            second_tx.commit()  # would be 120 of 100
        assert error.value.orig.sqlstate == "23514"
    assert allocated(migrated_db, tenant_a) == Decimal("60.00")


def test_payment_amount_cannot_drop_below_what_is_allocated(migrated_db, tenant_a):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        allocate_to_invoice(
            session, payment_id=tenant_a.payment_id, invoice_id=tenant_a.invoice_id,
            amount=Decimal("60.00"),
        )
    with pytest.raises(IntegrityError) as error:
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            session.execute(update(Payment).values(amount=Decimal("50.00")))
    assert error.value.orig.sqlstate == "23514"
