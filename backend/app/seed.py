"""Development seed data:  python -m app.seed

* Refuses to run unless ENVIRONMENT=local.
* Safe to run twice: every row has a deterministic id and is inserted with ON CONFLICT DO NOTHING,
  so a second run creates nothing new.
* Contains no real personal data: names are generic, e-mail addresses end in .example.com, and
  phone numbers are synthetic (+91 9000 0xxxxx). Treat those numbers as NOT to be messaged: this
  is a dev database, and WhatsApp sending must stay disabled against it.
* Runs through the RUNTIME role and tenant_session(), so it exercises row level security too.
"""

from __future__ import annotations

import sys
import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from app.config import get_settings
from app.db import get_engine, system_session, tenant_session
from app.models import (
    DataSource,
    Invoice,
    Party,
    Payment,
    PaymentAllocation,
    Tenant,
    TenantProfile,
    TenantSettings,
    User,
)

_NAMESPACE = uuid.UUID("5eed5eed-0000-4000-8000-00000d0c5eed")
_CENT = Decimal("0.01")

TENANTS = (
    {"slug": "demo-traders", "name": "Demo Traders Pvt Ltd"},
    {"slug": "demo-agencies", "name": "Demo Agencies LLP"},
)
ROLES = ("owner", "accountant", "staff", "viewer")
SURNAMES = ("Sharma", "Patil", "Kulkarni", "Mehta", "Iyer", "Desai", "Nair", "Joshi")
KINDS = ("Traders", "Enterprises", "Agencies", "Stores", "Distributors")
PARTIES_PER_TENANT = 40


def _id(*parts: object) -> uuid.UUID:
    """Deterministic id: the same inputs always give the same UUID (this is what makes the seed
    idempotent)."""
    return uuid.uuid5(_NAMESPACE, "/".join(str(p) for p in parts))


def _money(value: Decimal) -> Decimal:
    return value.quantize(_CENT)


def _aging_bucket(party_index: int, k: int) -> tuple[str, int]:
    """(label, days until due; negative = days late). Spread over current / 30 / 60 / 90+."""
    bucket = (party_index + k) % 4
    if bucket == 0:
        return "current", 3 + (party_index * 5 + k * 3) % 18
    if bucket == 1:
        return "30", -(25 + (party_index + k) % 11)
    if bucket == 2:
        return "60", -(55 + (party_index * 2 + k) % 11)
    return "90+", -(95 + (party_index * 7 + k * 5) % 60)


def _seed_tenant(
    tenant: dict, tenant_number: int, today: date, now: datetime, engine: Engine | None = None,
    with_tenant_config: bool = True,
) -> None:
    tenant_id = _id("tenant", tenant["slug"])
    tally_id = _id(tenant["slug"], "data_source", "tally")
    manual_id = _id(tenant["slug"], "data_source", "manual")

    with tenant_session(tenant_id, engine=engine) as session:
        if with_tenant_config:  # these tables exist only from migration 0009
            session.execute(  # every tenant has a profile and settings (P4)
                insert(TenantProfile)
                .values(tenant_id=tenant_id, legal_name=tenant["name"], display_name=tenant["name"])
                .on_conflict_do_nothing()
            )
            session.execute(
                insert(TenantSettings).values(tenant_id=tenant_id).on_conflict_do_nothing()
            )
        session.execute(
            insert(DataSource)
            .values(
                [
                    {"id": tally_id, "tenant_id": tenant_id, "kind": "tally", "name": "Demo Tally"},
                    {
                        "id": manual_id, "tenant_id": tenant_id, "kind": "manual",
                        "name": "Manual entry",
                    },
                ]  # fmt: skip
            )
            .on_conflict_do_nothing()
        )
        session.execute(
            insert(User)
            .values(
                [
                    {
                        "id": _id(tenant["slug"], "user", role),
                        "tenant_id": tenant_id,
                        "name": f"Demo {role.title()}",
                        "email": f"{role}@{tenant['slug']}.example.com",
                        "role": role,
                    }
                    for role in ROLES
                ]
            )
            .on_conflict_do_nothing()
        )

        parties, invoices, payments, allocations = [], [], [], []
        for i in range(PARTIES_PER_TENANT):
            party_id = _id(tenant["slug"], "party", i)
            has_phone = i % 7 != 3  # about one party in seven has no phone number
            opted_in = has_phone and i % 3 != 0
            parties.append(
                {
                    "id": party_id,
                    "tenant_id": tenant_id,
                    "data_source_id": tally_id,
                    "source_id": f"LEDGER-{i + 1:04d}",
                    "name": f"{SURNAMES[i % len(SURNAMES)]} "
                    f"{KINDS[(i // len(SURNAMES)) % len(KINDS)]} {i + 1:02d}",
                    "phone_e164": f"+919000{tenant_number}{i:05d}" if has_phone else None,
                    "email": f"accounts{i + 1}@party{i + 1}.example.com" if i % 2 == 0 else None,
                    "credit_days": (15, 30, 45, 60)[i % 4],
                    "language": ("en", "hi", "mr")[i % 3],
                    "whatsapp_opt_in": opted_in,
                    "opt_in_source": "legacy_unverified" if opted_in else None,
                    "opt_in_at": now if opted_in else None,
                    "tags": ["demo"],
                }
            )
            for k in range(5 + (i % 6)):  # 5..10 invoices per party -> 296 per tenant
                _label, days_until_due = _aging_bucket(i, k)
                due = today + timedelta(days=days_until_due)
                original = _money(
                    Decimal(5000 + ((i * 37 + k * 113) % 90) * 1000)
                    + Decimal((i * 7 + k * 3) % 100) / 100
                )
                roll = (i * 31 + k * 17) % 20
                late = days_until_due < 0
                if roll < 5:
                    outcome = "paid"
                elif roll < 9:
                    outcome = "partial"
                elif roll == 9 and late:
                    outcome = "disputed"
                else:
                    outcome = "open"
                paid_amount = (
                    original
                    if outcome == "paid"
                    else _money(original * Decimal("0.4"))
                    if outcome == "partial"
                    else Decimal("0.00")
                )
                invoice_id = _id(tenant["slug"], "invoice", i, k)
                invoice_date = due - timedelta(days=(15, 30, 45, 60)[i % 4])
                invoices.append(
                    {
                        "id": invoice_id,
                        "tenant_id": tenant_id,
                        "party_id": party_id,
                        "data_source_id": tally_id,
                        "source_id": f"INV-{i + 1:04d}-{k + 1:02d}",
                        "invoice_number": f"INV/{i + 1:03d}/{k + 1:02d}",
                        "invoice_date": invoice_date,
                        "due_date": due,
                        "original_amount": original,
                        "pending_amount": original - paid_amount,
                        "status": outcome,
                        "paid_at": now if outcome == "paid" else None,
                        "last_synced_at": now,
                    }
                )
                if paid_amount > 0:
                    payment_id = _id(tenant["slug"], "payment", i, k)
                    payments.append(
                        {
                            "id": payment_id,
                            "tenant_id": tenant_id,
                            "party_id": party_id,
                            "amount": paid_amount,
                            "method": ("upi", "bank", "cash", "cheque")[(i + k) % 4],
                            "source": "tally_sync",
                            "data_source_id": tally_id,
                            "external_id": f"RCPT-{i + 1:04d}-{k + 1:02d}",
                            "received_at": datetime.combine(
                                min(today, invoice_date + timedelta(days=20)), time(10, 0), UTC
                            ),
                        }
                    )
                    allocations.append(
                        {
                            "id": _id(tenant["slug"], "allocation", i, k),
                            "tenant_id": tenant_id,
                            "payment_id": payment_id,
                            "invoice_id": invoice_id,
                            "amount": paid_amount,
                        }
                    )

        # Parents first, children after (composite foreign keys). Rows are inserted in chunks.
        for model, rows in (
            (Party, parties),
            (Invoice, invoices),
            (Payment, payments),
            (PaymentAllocation, allocations),
        ):
            for start in range(0, len(rows), 200):
                session.execute(
                    insert(model).values(rows[start : start + 200]).on_conflict_do_nothing()
                )


def seed(engine: Engine | None = None, *, with_tenant_config: bool = True) -> None:
    """Create the demo data (idempotent)."""
    now = datetime.now(UTC)
    today = now.date()
    with system_session(engine=engine) as session:
        session.execute(
            insert(Tenant)
            .values(
                [
                    {"id": _id("tenant", t["slug"]), "slug": t["slug"], "name": t["name"]}
                    for t in TENANTS
                ]
            )
            .on_conflict_do_nothing()
        )
    for number, tenant in enumerate(TENANTS):
        _seed_tenant(tenant, number, today, now, engine, with_tenant_config)


def _count(session, model, *conditions) -> int:
    return session.execute(
        select(func.count()).select_from(model).where(*conditions)
    ).scalar_one()


def summary(engine: Engine | None = None) -> list[dict]:
    """Counts read back from the database (this is what gets printed)."""
    rows = []
    for tenant in TENANTS:
        with tenant_session(_id("tenant", tenant["slug"]), engine=engine) as session:
            rows.append(
                {
                    "tenant": tenant["slug"],
                    "users": _count(session, User),
                    "parties": _count(session, Party),
                    "parties_without_phone": _count(session, Party, Party.phone_e164.is_(None)),
                    "invoices": _count(session, Invoice),
                    "disputed_invoices": _count(session, Invoice, Invoice.status == "disputed"),
                    "payments": _count(session, Payment),
                    "allocations": _count(session, PaymentAllocation),
                    "total_pending": session.execute(
                        select(func.sum(Invoice.pending_amount))
                    ).scalar_one(),
                }
            )
    return rows


def print_summary(rows: list[dict]) -> None:
    for row in rows:
        print(" ".join(f"{key}={value}" for key, value in row.items()))


def main(environment: str | None = None, engine: Engine | None = None) -> int:
    env = environment or get_settings().environment
    if env != "local":
        print(
            f"Refusing to seed: ENVIRONMENT is {env!r}. Seeding is for local development only.",
            file=sys.stderr,
        )
        return 1
    target = engine or get_engine()
    seed(target)
    print_summary(summary(target))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
