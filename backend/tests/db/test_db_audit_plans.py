"""GET /audit uses its index on 100,000 events (EXPLAIN, as the RUNTIME role under RLS)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

from app.db import system_session, tenant_session
from app.security.audit import build_events_statement
from app.security.audit_query import AuditQuery, encode_cursor

EVENTS = 100_000
INDEX = "ix_audit_log_tenant_created_at_id"


@pytest.fixture(scope="module")
def audit_data(migrated_module_db):
    db = migrated_module_db
    tenant = uuid.uuid4()
    with system_session(engine=db.app_engine) as session:
        session.execute(
            text("INSERT INTO tenants (id, name, slug) VALUES (:id, 'Audit plans', :slug)"),
            {"id": tenant, "slug": f"audit-{tenant.hex[:10]}"},
        )
    with tenant_session(tenant, engine=db.app_engine) as session:
        session.execute(text("SET LOCAL statement_timeout = '300s'"))
        session.execute(
            text("INSERT INTO audit_log (tenant_id, action, entity, created_at) "
                 "SELECT :t, 'plan.test', 'thing', now() - g * INTERVAL '1 second' "
                 "FROM generate_series(1, :n) AS g"),
            {"t": tenant, "n": EVENTS},
        )
    with db.owner_engine.connect() as connection:
        connection.execute(text("ANALYZE audit_log"))
        connection.commit()
    return db, tenant


def plan_nodes(audit_data, query: AuditQuery) -> list[dict]:
    db, tenant = audit_data
    statement = build_events_statement(tenant, query)
    compiled = statement.compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
    )
    sql = str(compiled)
    with tenant_session(tenant, engine=db.app_engine) as session:
        raw = session.execute(text("EXPLAIN (FORMAT JSON) " + sql)).scalar_one()
    nodes, stack = [], [raw[0]["Plan"]]
    while stack:
        node = stack.pop()
        nodes.append(node)
        stack.extend(node.get("Plans", []))
    for node in nodes:
        print(f"  {node['Node Type']:<22} {node.get('Index Name', node.get('Relation Name', ''))}"
              f" {node.get('Index Cond', '')}")
    return nodes


def index_names(nodes: list[dict]) -> set[str]:
    return {n["Index Name"] for n in nodes if "Index Name" in n}


def test_the_first_page_reads_the_index_in_order_without_sorting(audit_data):
    print("\nfirst page (newest first):")
    nodes = plan_nodes(audit_data, AuditQuery(limit=50))
    assert INDEX in index_names(nodes)
    assert "Sort" not in {n["Node Type"] for n in nodes}  # the index already has the order
    assert "Seq Scan" not in {n["Node Type"] for n in nodes}


def test_a_later_page_starts_from_the_cursor_using_the_index(audit_data):
    print("\nnext page (keyset cursor):")
    middle = datetime.now(UTC) - timedelta(seconds=50_000)
    cursor = (middle, uuid.uuid4())
    assert encode_cursor(*cursor)  # a real cursor value
    nodes = plan_nodes(audit_data, AuditQuery(cursor=cursor, limit=50))
    assert INDEX in index_names(nodes)
    assert "Sort" not in {n["Node Type"] for n in nodes}
    conditions = " ".join(n.get("Index Cond", "") for n in nodes)
    assert "created_at" in conditions  # the cursor position is an index condition, not a filter


def test_a_date_range_uses_the_index(audit_data):
    print("\ndate range:")
    now = datetime.now(UTC)
    query = AuditQuery(since=now - timedelta(seconds=2000), until=now - timedelta(seconds=1000))
    nodes = plan_nodes(audit_data, query)
    assert INDEX in index_names(nodes)
    assert "Seq Scan" not in {n["Node Type"] for n in nodes}
    assert "created_at" in " ".join(n.get("Index Cond", "") for n in nodes)
