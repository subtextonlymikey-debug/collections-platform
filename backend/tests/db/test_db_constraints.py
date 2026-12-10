"""Every CHECK rejects bad data, unique rules hold, money stays exact."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time
from decimal import Decimal

import pytest
from sqlalchemy import CheckConstraint, func, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from app.db import system_session, tenant_session
from app.models import Base, Payment

T = Base.metadata.tables
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def valid_row(table: str, t) -> dict:
    """A row that satisfies every constraint of ``table`` for tenant data ``t``."""
    token = uuid.uuid4().hex[:10]
    rows = {
        "tenants": {"name": "T", "slug": f"t-{token}"},
        "users": {
            "tenant_id": t.id, "name": "U", "email": f"{token}@x.example.com", "role": "staff",
        },
        "data_sources": {"tenant_id": t.id, "kind": "manual", "name": "M"},
        "api_keys": {"tenant_id": t.id, "label": "k", "key_prefix": token, "key_hash": "h"},
        "parties": {"tenant_id": t.id, "data_source_id": t.source_id, "name": "P"},
        "invoices": {
            "tenant_id": t.id, "party_id": t.party_id, "data_source_id": t.source_id,
            "invoice_number": token, "invoice_date": date(2026, 1, 1),
            "due_date": date(2026, 2, 1), "original_amount": Decimal("100.00"),
            "pending_amount": Decimal("100.00"),
        },
        "payments": {
            "tenant_id": t.id, "party_id": t.party_id, "amount": Decimal("10.00"),
            "method": "upi", "source": "manual", "received_at": NOW,
        },
        "payment_allocations": {
            "tenant_id": t.id, "payment_id": t.payment_id, "invoice_id": t.invoice_id,
            "amount": Decimal("1.00"),
        },
        "credit_notes": {
            "tenant_id": t.id, "party_id": t.party_id, "data_source_id": t.source_id,
            "number": token, "amount": Decimal("5.00"), "issued_on": date(2026, 1, 1),
        },
        "sync_runs": {"tenant_id": t.id, "data_source_id": t.source_id},
        "webhook_events": {"source": "razorpay", "event_id": token, "payload": {"a": 1}},
        "audit_log": {"tenant_id": t.id, "action": "x", "entity": "y"},
        "refresh_tokens": {
            "tenant_id": t.id, "user_id": t.user_id, "family_id": uuid.uuid4(),
            "token_hash": uuid.uuid4().hex * 2, "expires_at": datetime(2030, 1, 1, tzinfo=UTC),
        },
    }  # fmt: skip
    return rows[table]


def insert_row(db, t, table: str, **overrides) -> None:
    row = {**valid_row(table, t), **overrides}
    if table in ("tenants", "webhook_events"):  # no row level security on these two
        with system_session(engine=db.app_engine) as session:
            session.execute(insert(T[table]).values(**row))
    else:
        with tenant_session(t.id, engine=db.app_engine) as session:
            session.execute(insert(T[table]).values(**row))


def d(value: str) -> Decimal:
    return Decimal(value)


# (table, constraint that must reject it, overrides that break it)
BAD_ROWS = [
    ("tenants", "ck_tenants_status_valid", {"status": "gone"}),
    ("tenants", "ck_tenants_slug_format", {"slug": "Bad Slug"}),
    ("tenants", "ck_tenants_send_window_order",
     {"send_window_start": time(20, 0), "send_window_end": time(9, 0)}),
    ("users", "ck_users_role_valid", {"role": "root"}),
    ("data_sources", "ck_data_sources_kind_valid", {"kind": "fax"}),
    ("data_sources", "ck_data_sources_status_valid", {"status": "bogus"}),
    ("data_sources", "ck_data_sources_agent_status_valid", {"agent_status": "bogus"}),
    ("data_sources", "ck_data_sources_config_is_object", {"config": []}),
    ("data_sources", "ck_data_sources_config_no_secret_keys", {"config": {"password": "x"}}),
    ("parties", "ck_parties_phone_e164_format", {"phone_e164": "9876543210"}),
    ("parties", "ck_parties_phone_e164_format", {"phone_e164": "+0123456789"}),
    ("parties", "ck_parties_phone_e164_format", {"phone_e164": "+91 98765 43210"}),
    ("parties", "ck_parties_language_valid", {"language": "fr"}),
    ("parties", "ck_parties_credit_days_non_negative", {"credit_days": -1}),
    ("parties", "ck_parties_opt_in_has_evidence", {"whatsapp_opt_in": True}),
    ("invoices", "ck_invoices_original_amount_non_negative",
     {"original_amount": d("-1.00"), "pending_amount": d("-1.00")}),
    ("invoices", "ck_invoices_pending_amount_non_negative", {"pending_amount": d("-0.01")}),
    ("invoices", "ck_invoices_pending_within_original",
     {"original_amount": d("10.00"), "pending_amount": d("10.01")}),
    ("invoices", "ck_invoices_currency_iso", {"currency": "inr"}),
    ("invoices", "ck_invoices_status_valid", {"status": "lost"}),
    ("payments", "ck_payments_amount_positive", {"amount": d("0.00")}),
    ("payments", "ck_payments_amount_positive", {"amount": d("-5.00")}),
    ("payments", "ck_payments_currency_iso", {"currency": "RUPEE"}),
    ("payments", "ck_payments_method_valid", {"method": "barter"}),
    ("payments", "ck_payments_source_valid", {"source": "telepathy"}),
    ("payment_allocations", "ck_payment_allocations_amount_positive", {"amount": d("0.00")}),
    ("credit_notes", "ck_credit_notes_amount_non_negative", {"amount": d("-1.00")}),
    ("credit_notes", "ck_credit_notes_currency_iso", {"currency": "X"}),
    ("sync_runs", "ck_sync_runs_status_valid", {"status": "sleeping"}),
    ("sync_runs", "ck_sync_runs_records_received_non_negative", {"records_received": -1}),
    ("sync_runs", "ck_sync_runs_records_changed_non_negative", {"records_changed": -1}),
    ("sync_runs", "ck_sync_runs_finished_after_started",
     {"started_at": datetime(2026, 1, 2, tzinfo=UTC),
      "finished_at": datetime(2026, 1, 1, tzinfo=UTC)}),
    ("webhook_events", "ck_webhook_events_source_valid", {"source": "sms"}),
    ("refresh_tokens", "ck_refresh_tokens_token_hash_is_sha256_hex", {"token_hash": "abc"}),
]  # fmt: skip


@pytest.mark.parametrize(
    ("table", "constraint", "overrides"),
    BAD_ROWS,
    ids=[f"{c}-{i}" for i, (_t, c, _o) in enumerate(BAD_ROWS)],
)
def test_check_constraint_rejects_bad_data(migrated_db, tenant_a, table, constraint, overrides):
    with pytest.raises(IntegrityError) as error:
        insert_row(migrated_db, tenant_a, table, **overrides)
    assert error.value.orig.diag.constraint_name == constraint


VALID_TABLES = [
    "tenants", "users", "data_sources", "parties", "invoices",
    "payments", "credit_notes", "sync_runs", "webhook_events", "refresh_tokens",
]  # fmt: skip


@pytest.mark.parametrize("table", VALID_TABLES)
def test_valid_rows_are_accepted(migrated_db, tenant_a, table):
    insert_row(migrated_db, tenant_a, table)  # proves BAD_ROWS fail for the right reason


def test_every_check_constraint_has_a_rejection_test():
    in_models = set()
    for table in T.values():
        for constraint in table.constraints:
            if isinstance(constraint, CheckConstraint):
                name = str(constraint.name)
                in_models.add(name if name.startswith("ck_") else f"ck_{table.name}_{name}")
    assert in_models == {constraint for _t, constraint, _o in BAD_ROWS}


# --- unique rules ----------------------------------------------------------------------------


@pytest.mark.parametrize("table", ["parties", "invoices", "credit_notes"])
def test_same_source_id_is_never_stored_twice(migrated_db, tenant_a, table):
    insert_row(migrated_db, tenant_a, table, source_id="SRC-1")
    with pytest.raises(IntegrityError) as error:
        insert_row(migrated_db, tenant_a, table, source_id="SRC-1")
    assert error.value.orig.diag.constraint_name == f"uq_{table}_source"

    # An importer using ON CONFLICT DO NOTHING creates no second row either.
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        result = session.execute(
            pg_insert(T[table])
            .values(**{**valid_row(table, tenant_a), "source_id": "SRC-1"})
            .on_conflict_do_nothing()
            .returning(T[table].c.tenant_id)
        )
        # RETURNING gives back no row when the conflicting row was skipped. (rowcount is -1 for
        # some INSERT ... RETURNING statements, so it is not used here.)
        assert result.all() == []
        count = session.execute(
            select(func.count()).select_from(T[table]).where(T[table].c.source_id == "SRC-1")
        ).scalar_one()
    assert count == 1


@pytest.mark.parametrize("table", ["parties", "invoices", "credit_notes"])
def test_rows_without_source_id_are_not_deduplicated(migrated_db, tenant_a, table):
    insert_row(migrated_db, tenant_a, table)  # manual entries have no source_id
    insert_row(migrated_db, tenant_a, table)


def test_user_email_is_unique_per_tenant_ignoring_case(migrated_db, tenant_a, tenant_b):
    insert_row(migrated_db, tenant_a, "users", email="Same@Example.com")
    with pytest.raises(IntegrityError) as error:
        insert_row(migrated_db, tenant_a, "users", email="same@example.COM")
    assert error.value.orig.diag.constraint_name == "uq_users_tenant_lower_email"
    insert_row(migrated_db, tenant_b, "users", email="same@example.com")  # other tenant: fine


def test_webhook_event_repeated_is_rejected(migrated_db, tenant_a):
    insert_row(migrated_db, tenant_a, "webhook_events", event_id="evt-1")
    with pytest.raises(IntegrityError) as error:
        insert_row(migrated_db, tenant_a, "webhook_events", event_id="evt-1")
    assert error.value.orig.diag.constraint_name == "uq_webhook_events_source_event_id"
    insert_row(migrated_db, tenant_a, "webhook_events", event_id="evt-1", source="whatsapp")
    with system_session(engine=migrated_db.app_engine) as session:
        again = session.execute(
            pg_insert(T["webhook_events"])
            .values(**{**valid_row("webhook_events", tenant_a), "event_id": "evt-1"})
            .on_conflict_do_nothing()
            .returning(T["webhook_events"].c.event_id)
        )
        assert again.all() == []  # "already received": processed once, not twice


def test_gateway_payment_delivered_twice_is_one_payment(migrated_db, tenant_a):
    insert_row(migrated_db, tenant_a, "payments", external_id="pay_1", source="razorpay")
    with pytest.raises(IntegrityError) as error:
        insert_row(migrated_db, tenant_a, "payments", external_id="pay_1", source="razorpay")
    assert error.value.orig.diag.constraint_name == "uq_payments_external"


def test_api_key_prefix_is_globally_unique(migrated_db, tenant_a, tenant_b):
    insert_row(migrated_db, tenant_a, "api_keys", key_prefix="pfx_abc")
    with pytest.raises(IntegrityError):
        insert_row(migrated_db, tenant_b, "api_keys", key_prefix="pfx_abc")


# --- money ---------------------------------------------------------------------------------------


def test_money_sums_stay_exact_in_the_database(migrated_db, tenant_a):
    insert_row(migrated_db, tenant_a, "payments", amount=Decimal("0.10"))
    insert_row(migrated_db, tenant_a, "payments", amount=Decimal("0.20"))
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        total = session.execute(
            select(func.sum(Payment.amount)).where(Payment.amount < Decimal("1.00"))
        ).scalar_one()
    assert isinstance(total, Decimal)
    assert total == Decimal("0.30")  # a float column would give 0.30000000000000004


def test_float_money_never_reaches_the_database(migrated_db, tenant_a):
    from sqlalchemy.exc import StatementError

    with pytest.raises((TypeError, StatementError)):
        insert_row(migrated_db, tenant_a, "payments", amount=0.1)


def test_updated_at_is_refreshed_by_the_database_even_for_raw_sql(migrated_db, tenant_a):
    from sqlalchemy import text

    def read() -> tuple:
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            return session.execute(
                text("SELECT created_at, updated_at FROM parties WHERE id = :id"),
                {"id": tenant_a.party_id},
            ).one()

    before = read()
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:  # raw SQL, no ORM
        session.execute(
            text("UPDATE parties SET notes = 'touched' WHERE id = :id"), {"id": tenant_a.party_id}
        )
    after = read()
    assert after[1] > before[1]
    assert after[0] == before[0]
