"""Data-layer guard for payment allocations (not business logic: it only protects an invariant).

Invariant: the total allocated from one payment never exceeds the payment amount.
Two layers enforce it: this function (clear error, checked first) and a deferred constraint
trigger in the database (migration 0004) that also covers raw SQL and concurrent writers.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Payment, PaymentAllocation


class AllocationExceedsPayment(ValueError):
    """Raised when an allocation would push the allocated total above the payment amount."""


def allocate_to_invoice(
    session: Session, *, payment_id: uuid.UUID, invoice_id: uuid.UUID, amount: Decimal
) -> PaymentAllocation:
    """Allocate ``amount`` of a payment to an invoice. Use a tenant_session()."""
    if isinstance(amount, float) or not isinstance(amount, Decimal):
        raise TypeError("amount must be a Decimal")
    if amount <= 0:
        raise ValueError("amount must be greater than zero")

    # FOR NO KEY UPDATE serialises concurrent allocations to the same payment: the second caller
    # waits here, then sees the first caller's committed allocation in the sum below.
    payment = session.execute(
        select(Payment).where(Payment.id == payment_id).with_for_update(key_share=True)
    ).scalar_one()
    allocated: Decimal = session.execute(
        select(func.coalesce(func.sum(PaymentAllocation.amount), 0)).where(
            PaymentAllocation.payment_id == payment_id
        )
    ).scalar_one()
    allocated = Decimal(allocated)

    if allocated + amount > payment.amount:
        raise AllocationExceedsPayment(
            f"allocating {amount} would bring the total to {allocated + amount}, "
            f"above the payment amount {payment.amount}"
        )
    allocation = PaymentAllocation(
        tenant_id=payment.tenant_id, payment_id=payment_id, invoice_id=invoice_id, amount=amount
    )
    session.add(allocation)
    session.flush()
    return allocation
