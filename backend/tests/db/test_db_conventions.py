"""Conventions enforced on the models themselves (no database needed)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import CheckConstraint, Enum, Float, Index, UniqueConstraint, Uuid
from sqlalchemy.dialects.postgresql import ENUM

from app.models import Base
from app.models.types import Money

TABLES = Base.metadata.sorted_tables
TENANT_TABLES = [t for t in TABLES if "tenant_id" in t.c]


def test_expected_tables_only():
    """P2, P3 and P4 create exactly these (messaging, reminders, payment links: later tasks)."""
    assert {t.name for t in TABLES} == {
        "tenants", "users", "data_sources", "api_keys", "parties", "invoices", "payments",
        "payment_allocations", "credit_notes", "sync_runs", "webhook_events", "audit_log",
        "refresh_tokens", "tenant_profile", "tenant_settings", "tenant_holidays",
        "rate_limit_counters",  # P5: infrastructure table, no tenant_id by design
    }  # fmt: skip


@pytest.mark.parametrize("table", TABLES, ids=lambda t: t.name)
def test_uuid_primary_key_with_database_default(table):
    assert [c.name for c in table.primary_key.columns] == ["id"]
    column = table.c.id
    assert isinstance(column.type, Uuid)
    assert "gen_random_uuid()" in str(column.server_default.arg)


@pytest.mark.parametrize("table", TABLES, ids=lambda t: t.name)
def test_timestamps_are_timestamptz(table):
    for name in ("created_at", "updated_at"):
        if name in table.c:
            assert table.c[name].type.timezone is True
            assert table.c[name].nullable is False
    if table.name != "audit_log":  # append-only: created_at only
        assert "updated_at" in table.c


@pytest.mark.parametrize("table", TENANT_TABLES, ids=lambda t: t.name)
def test_tenant_id_is_not_null_foreign_key(table):
    column = table.c.tenant_id
    if table.name == "webhook_events":
        assert column.nullable is True  # filled in once the event is matched to a tenant
    else:
        assert column.nullable is False
    assert any(fk.column.table.name == "tenants" for fk in column.foreign_keys)


@pytest.mark.parametrize("table", [t for t in TENANT_TABLES if t.name != "webhook_events"],
                         ids=lambda t: t.name)  # fmt: skip
def test_every_index_starts_with_tenant_id(table):
    for index in table.indexes:
        assert index.expressions[0].name == "tenant_id", index.name
    for constraint in table.constraints:
        # api_keys.key_prefix is deliberately global: a key is looked up before the tenant is known.
        if isinstance(constraint, UniqueConstraint) and constraint.name != "uq_api_keys_key_prefix":
            assert next(iter(constraint.columns)).name == "tenant_id", constraint.name


def test_no_float_and_no_enum_types_anywhere():
    for table in TABLES:
        for column in table.c:
            assert not isinstance(column.type, Float | Enum | ENUM), (table.name, column.name)


def test_every_money_column_uses_the_exact_money_type():
    money_columns = {
        ("invoices", "original_amount"), ("invoices", "pending_amount"),
        ("payments", "amount"), ("payment_allocations", "amount"), ("credit_notes", "amount"),
    }  # fmt: skip
    for table_name, column_name in money_columns:
        assert isinstance(Base.metadata.tables[table_name].c[column_name].type, Money)
    for table in TABLES:  # nothing that looks like money may be a plain numeric
        for column in table.c:
            if column.type.__class__.__name__ in ("Numeric", "NUMERIC"):
                raise AssertionError(f"{table.name}.{column.name}: use Money")


@pytest.mark.parametrize("table", TABLES, ids=lambda t: t.name)
def test_every_check_constraint_is_named(table):
    for constraint in table.constraints:
        if isinstance(constraint, CheckConstraint):
            assert constraint.name, f"unnamed CHECK on {table.name}"
    assert all(isinstance(i, Index) and i.name for i in table.indexes)


def test_money_is_exact_decimal_arithmetic():
    assert Decimal("0.10") + Decimal("0.20") == Decimal("0.30")
    assert 0.1 + 0.2 != 0.3  # the float trap this project avoids


@pytest.mark.parametrize("bad", [0.1, True, 1.5e3, object()])
def test_money_rejects_float_bool_and_other_types(bad):
    with pytest.raises(TypeError):
        Money().process_bind_param(bad, None)


@pytest.mark.parametrize("bad", [Decimal("0.001"), "1.234", Decimal("NaN"), Decimal("Infinity")])
def test_money_rejects_extra_decimals_and_non_finite(bad):
    with pytest.raises(ValueError):
        Money().process_bind_param(bad, None)


@pytest.mark.parametrize("good", [Decimal("0.10"), "12.50", 7, Decimal("99999999999.99"), None])
def test_money_accepts_exact_values(good):
    assert Money().process_bind_param(good, None) == (None if good is None else Decimal(good))
