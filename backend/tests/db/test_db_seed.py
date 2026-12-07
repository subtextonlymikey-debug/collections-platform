"""Seed script: local only, idempotent, no real-looking personal data."""

from __future__ import annotations

from sqlalchemy import func, select

from app import seed
from app.db import system_session, tenant_session
from app.models import Party, Tenant, User


def test_seed_twice_gives_identical_counts(make_database, capsys):
    database = make_database()
    engine = database.app_engine

    assert seed.main(environment="local", engine=engine) == 0
    first = capsys.readouterr().out
    assert seed.main(environment="local", engine=engine) == 0
    second = capsys.readouterr().out

    print("--- first run ---\n" + first + "--- second run ---\n" + second)
    assert first == second
    rows = seed.summary(engine)
    assert len(rows) == 2
    for row in rows:
        assert row["users"] == 4
        assert row["parties"] == 40
        assert 280 <= row["invoices"] <= 320
        assert row["parties_without_phone"] > 0
        assert row["disputed_invoices"] > 0
        assert row["payments"] > 0
        assert row["payments"] == row["allocations"]


def test_seed_refuses_outside_local(make_database):
    database = make_database()
    for environment in ("staging", "production"):
        assert seed.main(environment=environment, engine=database.app_engine) == 1
    with system_session(engine=database.app_engine) as session:
        assert session.execute(select(func.count()).select_from(Tenant)).scalar_one() == 0


def test_seed_contains_only_synthetic_contact_data(make_database):
    database = make_database()
    seed.seed(database.app_engine)
    for tenant in seed.TENANTS:
        with tenant_session(seed._id("tenant", tenant["slug"]), engine=database.app_engine) as s:
            emails = list(s.execute(select(User.email)).scalars())
            party_emails = [e for e in s.execute(select(Party.email)).scalars() if e]
            phones = [p for p in s.execute(select(Party.phone_e164)).scalars() if p]
        assert {e.split("@")[0] for e in emails} == {"owner", "accountant", "staff", "viewer"}
        assert all(e.endswith(".example.com") for e in emails + party_emails)
        assert phones
        assert all(p.startswith("+919000") for p in phones)
