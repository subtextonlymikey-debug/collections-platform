"""The documented indexes are really used, on 100,000 invoices, as the RUNTIME role.

EXPLAIN runs inside tenant_session(), so row level security is in force exactly as in production
(RLS can stop PostgreSQL from using an index condition, which is why this is tested end to end).
Each test checks (a) the expected index is used, (b) its condition really contains the column we
filter on (not just the tenant prefix), and (c) there is no sequential scan of the table.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select, text

from app import seed_bulk
from app.db import tenant_session
from app.models import Invoice, Party

BIG_SLUG = "bulk-big"
BIG_INVOICES = 100_000
UNPAID_AND_PARTIAL_INDEXES = {
    "ix_invoices_tenant_due_date_unpaid",
    "ix_invoices_tenant_status_due_date",
}


@pytest.fixture(scope="module")
def bulk(migrated_module_db):
    db = migrated_module_db
    big = seed_bulk.seed_bulk(db.app_engine, slug=BIG_SLUG, invoices=BIG_INVOICES)
    seed_bulk.seed_bulk(db.app_engine, slug="bulk-small", invoices=5_000)
    with db.owner_engine.connect() as connection:  # fresh statistics, as autovacuum would give
        connection.execute(text("ANALYZE"))
        connection.commit()
    return db, big


def _nodes(plan: dict):
    yield plan
    for child in plan.get("Plans", []):
        yield from _nodes(child)


def explain(bulk, sql: str) -> list[dict]:
    db, tenant = bulk
    with tenant_session(tenant, engine=db.app_engine) as session:
        raw = session.execute(text("EXPLAIN (FORMAT JSON) " + sql)).scalar_one()
    nodes = list(_nodes(raw[0]["Plan"]))
    for node in nodes:
        detail = node.get("Index Name") or node.get("Relation Name") or ""
        print(f"  {node['Node Type']:<22} {detail:<42} {node.get('Index Cond', '')}")
    return nodes


def index_scans(nodes: list[dict]) -> dict[str, str]:
    return {n["Index Name"]: n.get("Index Cond", "") for n in nodes if "Index Name" in n}


def assert_no_seq_scan(nodes: list[dict], *tables: str) -> None:
    scanned = {n["Relation Name"] for n in nodes if n["Node Type"] == "Seq Scan"}
    assert not scanned & set(tables), f"sequential scan of {scanned & set(tables)}"


def test_bulk_data_was_loaded(bulk):
    db, tenant = bulk
    with tenant_session(tenant, engine=db.app_engine) as session:
        assert session.execute(select(func.count()).select_from(Invoice)).scalar_one() == (
            BIG_INVOICES
        )
        assert session.execute(select(func.count()).select_from(Party)).scalar_one() == (
            BIG_INVOICES // seed_bulk.INVOICES_PER_PARTY
        )


def test_bulk_seed_twice_adds_nothing(bulk):
    db, tenant = bulk
    seed_bulk.seed_bulk(db.app_engine, slug=BIG_SLUG, invoices=BIG_INVOICES)
    with tenant_session(tenant, engine=db.app_engine) as session:
        assert session.execute(select(func.count()).select_from(Invoice)).scalar_one() == (
            BIG_INVOICES
        )


def test_aging_report_uses_a_due_date_index(bulk):
    """Unpaid invoices 31-60 days overdue (one ageing bucket)."""
    print("\naging bucket, unpaid:")
    nodes = explain(
        bulk,
        "SELECT id, due_date, pending_amount FROM invoices "
        "WHERE status IN ('open', 'partial') "
        "AND due_date BETWEEN current_date - 60 AND current_date - 31",
    )
    used = index_scans(nodes)
    assert set(used) & UNPAID_AND_PARTIAL_INDEXES, used
    for name in set(used) & UNPAID_AND_PARTIAL_INDEXES:
        assert "due_date" in used[name], (name, used[name])
    assert_no_seq_scan(nodes, "invoices")


def test_disputed_by_status_and_due_date_uses_the_status_index(bulk):
    print("\ndisputed invoices, last 90 days:")
    nodes = explain(
        bulk,
        "SELECT id FROM invoices WHERE status = 'disputed' "
        "AND due_date BETWEEN current_date - 90 AND current_date",
    )
    used = index_scans(nodes)
    assert "ix_invoices_tenant_status_due_date" in used, used
    assert "status" in used["ix_invoices_tenant_status_due_date"]
    assert "due_date" in used["ix_invoices_tenant_status_due_date"]
    assert_no_seq_scan(nodes, "invoices")


def test_reminder_scheduler_uses_the_small_partial_index(bulk):
    """Next batch of overdue unpaid invoices, oldest first: the job that picks reminders."""
    print("\nreminder batch (oldest overdue unpaid first):")
    nodes = explain(
        bulk,
        "SELECT id, party_id, due_date FROM invoices "
        "WHERE status IN ('open', 'partial') AND due_date < current_date "
        "ORDER BY due_date LIMIT 100",
    )
    used = index_scans(nodes)
    assert "ix_invoices_tenant_due_date_unpaid" in used, used
    assert_no_seq_scan(nodes, "invoices")


def test_party_lookup_by_phone_uses_the_phone_index(bulk):
    print("\nparty by phone (incoming WhatsApp number):")
    nodes = explain(bulk, "SELECT id, name FROM parties WHERE phone_e164 = '+919000100042'")
    used = index_scans(nodes)
    assert "ix_parties_tenant_phone_e164" in used, used
    assert "phone_e164" in used["ix_parties_tenant_phone_e164"]
    assert_no_seq_scan(nodes, "parties")


def test_party_lookup_by_name_uses_the_lower_name_index(bulk):
    """Case-insensitive name search. Under row level security PostgreSQL only uses an index
    condition when every function in it is 'leakproof', and lower() is not. So the search goes
    through the stored column name_lower (= lower(name)) with a plain equality, which is."""
    print("\nparty by name (case-insensitive):")
    nodes = explain(bulk, "SELECT id FROM parties WHERE name_lower = 'party 777 enterprises'")
    used = index_scans(nodes)
    names = ("ix_parties_tenant_name_lower", "ix_parties_tenant_name_lower_pattern")
    index = next((name for name in names if name in used), None)
    assert index is not None, used
    assert "name_lower" in used[index], used
    assert_no_seq_scan(nodes, "parties")


def test_invoices_of_one_party_use_the_party_index(bulk):
    print("\ninvoices of one party:")
    party = seed_bulk.party_uuid(BIG_SLUG, 777)
    sql = "SELECT id FROM invoices WHERE party_id = 'PARTY'"
    nodes = explain(bulk, sql.replace("PARTY", str(party)))
    used = index_scans(nodes)
    assert "ix_invoices_tenant_party_id" in used, used
    assert "party_id" in used["ix_invoices_tenant_party_id"]
    assert_no_seq_scan(nodes, "invoices")


def test_partial_unpaid_index_is_smaller_than_the_full_status_index(bulk):
    """The reason the partial index exists: it only holds unpaid rows."""
    db, _tenant = bulk
    with db.owner_engine.connect() as connection:
        sizes = dict(
            connection.execute(
                text("SELECT c.relname, pg_relation_size(c.oid) FROM pg_class c "
                     "WHERE c.relname IN ('ix_invoices_tenant_due_date_unpaid', "
                     "'ix_invoices_tenant_status_due_date')")
            ).all()
        )
    print("index sizes (bytes):", json.dumps(sizes))
    assert sizes["ix_invoices_tenant_due_date_unpaid"] < sizes["ix_invoices_tenant_status_due_date"]
