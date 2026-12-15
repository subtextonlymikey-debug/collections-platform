"""Listing and search: filters, strict parameters, keyset pagination, and (at 20,000 parties)
proof that name-prefix, phone and GSTIN lookups use an index as the RUNTIME role."""

from __future__ import annotations

import json
import time

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

from app.db import tenant_session
from app.parties import service
from app.parties.query import PartyQuery, decode_cursor, prefix_upper_bound
from tests.auth_support import auth_env  # noqa: F401
from tests.db.conftest import create_tenant
from tests.db.party_support import (
    GSTIN,
    PHONE,
    PHONE_2,
    data_source,
    ingest,
    make_party,
    patch,
    sp,
    team,
)

pytestmark = pytest.mark.db


def page(env, token, query=""):
    response = env.request("GET", f"/parties{query}", token)
    assert response.status_code == 200, response.text
    return response.json()


def test_filters(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    sharma = make_party(auth_env, owner, "Sharma Traders", phone=PHONE, gstin=GSTIN,
                        language="hi", tags=["vip", "north"])["id"]  # fmt: skip
    shar_stores = make_party(auth_env, owner, "SHARMA Stores", language="mr")["id"]
    verma = make_party(auth_env, owner, "Verma & Sons", phone=PHONE_2, tags=["north"])["id"]
    assert patch(auth_env, owner, verma, {"do_not_remind": True}, 1).status_code == 200

    def ids(query):
        return [item["id"] for item in page(auth_env, owner, f"?{query}")["items"]]

    assert ids("") == [shar_stores, sharma, verma]  # ordered by name
    assert ids("q=sharma") == [shar_stores, sharma]  # case-insensitive prefix, ordered by name
    assert ids("q=SHARMA%20T") == [sharma]
    assert ids("q=harma") == []  # a prefix, not a substring
    assert ids("q=%25") == [] and ids("q=_") == []  # no wildcards: % and _ are plain characters
    assert ids(f"phone={PHONE}") == [sharma] and ids("phone=98765%2043210") == [sharma]
    assert ids(f"gstin={GSTIN.lower()}") == [sharma]
    assert ids("language=mr") == [shar_stores]
    assert ids("tag=North") == [sharma, verma]
    assert ids("do_not_remind=true") == [verma] and len(ids("do_not_remind=false")) == 2
    assert ids("can_message=true") == [] and len(ids("can_message=false")) == 3
    assert ids("q=sharma&tag=vip&language=hi") == [sharma]


@pytest.mark.parametrize(
    "query",
    [
        "nope=1", "limit=0", "limit=101", "limit=abc", "limit=1&limit=2", "cursor=%21%21",
        "cursor=AAAA", "q=", "q=a%00b", "phone=123", "gstin=BAD", "language=fr",
        "can_message=yes", "do_not_remind=1", "include_deleted=TRUE", "tag=%00", "q=" + "x" * 101,
    ],
)
def test_strict_parameters(auth_env, query):
    ws, tokens = team(auth_env)
    response = auth_env.request("GET", f"/parties?{query}", tokens["owner"])
    assert response.status_code == 422, response.text
    assert set(response.json()["error"]) == {"code", "message"}
    assert "SECRET" not in response.text


def test_pagination_is_stable_with_no_duplicates_or_gaps_while_rows_are_inserted(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    originals = {make_party(auth_env, owner, f"Party {i:03d}")["id"] for i in range(25)}
    originals |= {make_party(auth_env, owner, "Same Name")["id"] for _ in range(9)}  # ties
    seen: list[str] = []
    cursor = None
    for round_number in range(100):
        suffix = "" if cursor is None else f"&cursor={cursor}"
        body = page(auth_env, owner, f"?limit=7{suffix}")
        seen += [item["id"] for item in body["items"]]
        if round_number < 3:  # new rows land before, inside and after the cursor position
            for name in (f"Aaa {round_number}", f"Party 0{round_number}5 b", f"Zzz {round_number}"):
                make_party(auth_env, owner, name)
        cursor = body["next_cursor"]
        if cursor is None:
            break
        assert len(body["items"]) == 7
    assert cursor is None, "the pages never ended"
    assert len(seen) == len(set(seen)), "a row was returned twice"
    assert originals <= set(seen), "a row that existed all along was skipped"
    everything = page(auth_env, owner, "?limit=100")
    assert everything["next_cursor"] is None
    in_database_order = [item["id"] for item in everything["items"] if item["id"] in set(seen)]
    assert seen == in_database_order, "the pages follow the database order"


def test_a_cursor_for_a_row_in_the_same_tenant_continues_after_it(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    for name in ("A", "B", "C", "D"):
        make_party(auth_env, owner, name)
    first = page(auth_env, owner, "?limit=2")
    assert [i["name"] for i in first["items"]] == ["A", "B"]
    second = page(auth_env, owner, f"?limit=2&cursor={first['next_cursor']}")
    assert [i["name"] for i in second["items"]] == ["C", "D"] and second["next_cursor"] is None


def test_imported_and_manual_parties_list_together_and_flag_their_origin(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    source = data_source(auth_env, ws)
    ingest(auth_env, ws, source, [sp("P1", phone=PHONE)])
    make_party(auth_env, owner, "Manual Co")
    flags = {i["name"]: i["managed_by_source"] for i in page(auth_env, owner)["items"]}
    assert flags == {"Manual Co": False, "Sample Traders": True}

# ----- 20,000 parties: the indexes are really used -----
# ----- 20,000 parties: the indexes are really used -----

BIG = 20_000


@pytest.fixture(scope="module")
def big(migrated_module_db):
    db = migrated_module_db
    tenant = create_tenant(db)
    with tenant_session(tenant.id, engine=db.app_engine) as session:
        session.execute(
            text(
                "INSERT INTO parties (tenant_id, data_source_id, name, phone_e164, gstin) "
                "SELECT :t, :s, 'Party ' || g || ' Traders', '+91' || (6000000000 + g)::text, "
                "CASE WHEN g % 400 = 0 THEN :gstin END FROM generate_series(1, :n) AS g"
            ),
            {"t": tenant.id, "s": tenant.source_id, "gstin": GSTIN, "n": BIG},
        )
    with db.owner_engine.connect() as connection:
        connection.execute(text("ANALYZE"))
        connection.commit()
    return db, tenant


def explain(big, sql: str) -> tuple[list[dict], float]:
    db, tenant = big
    with tenant_session(tenant.id, engine=db.app_engine) as session:
        raw = session.execute(text("EXPLAIN (ANALYZE, FORMAT JSON) " + sql)).scalar_one()
    if isinstance(raw, str):
        raw = json.loads(raw)
    nodes: list[dict] = []

    def walk(plan):
        nodes.append(plan)
        for child in plan.get("Plans", []):
            walk(child)

    walk(raw[0]["Plan"])
    for node in nodes:
        detail = node.get("Index Name") or node.get("Relation Name") or ""
        print(f"  {node['Node Type']:<22} {detail:<42} {node.get('Index Cond', '')}")
    return nodes, raw[0]["Execution Time"]


def used_indexes(nodes):
    return {n["Index Name"]: n.get("Index Cond", "") for n in nodes if "Index Name" in n}


def no_seq_scan_of_parties(nodes):
    scanned = {n["Relation Name"] for n in nodes if n["Node Type"] == "Seq Scan"}
    assert "parties" not in scanned, "sequential scan of parties"


def test_name_prefix_search_uses_the_pattern_index(big):
    low = "party 77"
    sql = (f"SELECT id FROM parties WHERE name_lower ~>=~ '{low}' "  # noqa: S608
           f"AND name_lower ~<~ '{prefix_upper_bound(low)}'")  # fmt: skip
    nodes, millis = explain(big, sql)
    print(f"\nname prefix search, {BIG} parties: {millis:.3f} ms")
    used = used_indexes(nodes)
    assert "ix_parties_tenant_name_lower_pattern" in used, used
    assert "name_lower" in used["ix_parties_tenant_name_lower_pattern"]
    no_seq_scan_of_parties(nodes)


def test_the_real_list_statement_uses_an_index_for_a_name_prefix(big):
    _, tenant = big
    statement = service.build_list_statement(tenant.id, PartyQuery(prefix="party 77", limit=50))
    sql = str(
        statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )
    nodes, millis = explain(big, sql)
    print(f"\nreal list statement, name prefix: {millis:.3f} ms")
    used = used_indexes(nodes)
    assert used, "no index used"
    assert set(used) & {"ix_parties_tenant_name_lower_pattern", "ix_parties_tenant_name_lower"}
    no_seq_scan_of_parties(nodes)


def test_phone_lookup_uses_the_phone_index(big):
    nodes, millis = explain(big, "SELECT id FROM parties WHERE phone_e164 = '+916000012345'")
    print(f"\nphone lookup, {BIG} parties: {millis:.3f} ms")
    used = used_indexes(nodes)
    assert "ix_parties_tenant_phone_e164" in used, used
    assert "phone_e164" in used["ix_parties_tenant_phone_e164"]
    no_seq_scan_of_parties(nodes)


def test_gstin_lookup_uses_the_gstin_index(big):
    nodes, millis = explain(big, f"SELECT id FROM parties WHERE gstin = '{GSTIN}'")  # noqa: S608
    print(f"\ngstin lookup, {BIG} parties: {millis:.3f} ms")
    used = used_indexes(nodes)
    assert "ix_parties_tenant_gstin" in used, used
    no_seq_scan_of_parties(nodes)


def test_paging_through_a_search_at_20000_parties_returns_exactly_the_matches(big):
    db, tenant = big
    with tenant_session(tenant.id, engine=db.app_engine) as session:
        expected = session.execute(
            text("SELECT count(*) FROM parties WHERE name_lower LIKE 'party 77%'")
        ).scalar_one()
    assert expected > 100
    total, cursor, started = 0, None, time.perf_counter()
    while True:
        query = PartyQuery(prefix="party 77", limit=100, cursor=cursor)
        with tenant_session(tenant.id, engine=db.app_engine) as session:
            rows, token = service.list_parties(session, tenant.id, query)
        total += len(rows)
        assert all(r.name_lower.startswith("party 77") for r in rows)
        if token is None:
            break
        cursor = decode_cursor(token)
    print(f"\npaged {total} matches in {(time.perf_counter() - started) * 1000:.1f} ms")
    assert total == expected


def test_a_list_statement_has_a_fixed_shape(big):
    _, tenant = big
    statement = service.build_list_statement(tenant.id, PartyQuery())
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "ORDER BY parties.name_lower, parties.id" in sql and "LIMIT" in sql
