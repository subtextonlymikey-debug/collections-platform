"""Shared helpers for the P7 database and API tests."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.ingest.service import ingest_batch
from app.tenants.validation import gstin_check_character
from tests.db.test_tenants_api import team  # noqa: F401  (re-exported for the P7 tests)

GSTIN = "27AAAAA0000A1Z" + gstin_check_character("27AAAAA0000A1Z")
GSTIN_2 = "29BBBBB1111B1Z" + gstin_check_character("29BBBBB1111B1Z")
PHONE = "9876543210"
E164 = "+919876543210"
PHONE_2 = "9123456780"
E164_2 = "+919123456780"
PERSONAL = ("Secret Traders", "secret@example.invalid", PHONE, PHONE_2, "private note")


def past(minutes: int = 5) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_party(env, token, name="Sharma Traders", **fields) -> dict:
    response = env.request("POST", "/parties", token, json={"name": name, **fields})
    assert response.status_code == 201, response.text
    return response.json()["party"]


def read(env, token, party_id) -> dict:
    response = env.request("GET", f"/parties/{party_id}", token)
    assert response.status_code == 200, response.text
    return response.json()["party"]


def patch(env, token, party_id, body, version, **kwargs):
    return env.request(
        "PATCH", f"/parties/{party_id}", token, json=body,
        headers={"If-Match": f'"{version}"'}, **kwargs,
    )  # fmt: skip


def grant(env, token, party_id, source="signed_form", at=None):
    return env.request(
        "POST", f"/parties/{party_id}/opt-in", token,
        json={"source": source, "at": at or past()},
    )  # fmt: skip


def merge(env, token, survivor, others):
    return env.request(
        "POST", "/parties/merge", token,
        json={"survivor_id": str(survivor), "merge_ids": [str(o) for o in others]},
    )  # fmt: skip


def error_code(response) -> str:
    return response.json()["error"]["code"]


def events(env, ws, pattern):
    return env.owner_sql(
        "SELECT action, before, after, user_id, entity_id FROM audit_log "
        "WHERE tenant_id = :t AND action LIKE :a ORDER BY created_at, id",
        t=ws.tenant_id, a=pattern,
    )  # fmt: skip


def row(env, party_id) -> dict:
    """The raw parties row (read with the owner role, so row level security does not apply)."""
    with env.database.owner_engine.connect() as connection:
        result = connection.execute(
            text("SELECT * FROM parties WHERE id = :i"), {"i": uuid.UUID(str(party_id))}
        )
        return dict(result.mappings().one())


def scalar(env, sql, **params):
    return env.owner_sql(sql, **params)[0][0]


def data_source(env, ws, kind="csv") -> uuid.UUID:
    source_id = uuid.uuid4()
    env.owner_sql(
        "INSERT INTO data_sources (id, tenant_id, kind, name) VALUES (:i, :t, :k, 'Imported')",
        i=source_id, t=ws.tenant_id, k=kind,
    )  # fmt: skip
    return source_id


def ingest(env, ws, source, records, **kwargs):
    return ingest_batch(ws.tenant_id, source, records, engine=env.database.app_engine, **kwargs)


def counts(result):
    return (result.created, result.updated, result.unchanged, result.rejected)


def sp(sid="P1", **extra) -> dict:
    return {"type": "party", "source_id": sid, "name": "Sample Traders", **extra}


def si(sid="I1", pid="P1", **extra) -> dict:
    return {
        "type": "invoice", "source_id": sid, "party_source_id": pid, "invoice_number": sid,
        "invoice_date": "2026-11-01", "due_date": "2026-12-01", "original_amount": "100.00",
        "pending_amount": "100.00", "status": "open", **extra,
    }  # fmt: skip


def party_by_source(env, ws, source_id) -> uuid.UUID:
    return scalar(
        env, "SELECT id FROM parties WHERE tenant_id = :t AND source_id = :s",
        t=ws.tenant_id, s=source_id,
    )  # fmt: skip


def add_invoice(env, ws, party_id, status="open", deleted=False) -> uuid.UUID:
    """An invoice written straight to the table (the owner role bypasses row level security)."""
    invoice_id = uuid.uuid4()
    pending = {"paid": "0.00", "written_off": "0.00", "partial": "40.00"}.get(status, "100.00")
    source = scalar(
        env, "SELECT data_source_id FROM parties WHERE id = :p", p=uuid.UUID(str(party_id))
    )
    env.owner_sql(
        "INSERT INTO invoices (id, tenant_id, party_id, data_source_id, invoice_number, "
        "invoice_date, due_date, original_amount, pending_amount, status, deleted_at) "
        "VALUES (:i, :t, :p, :s, :n, '2026-11-01', '2026-12-01', 100, :pend, :st, "
        "CASE WHEN :d THEN now() END)",
        i=invoice_id, t=ws.tenant_id, p=uuid.UUID(str(party_id)), s=source,
        n=f"INV-{invoice_id.hex[:8]}", pend=pending, st=status, d=deleted,
    )  # fmt: skip
    return invoice_id


def add_payment(env, ws, party_id) -> uuid.UUID:
    payment_id = uuid.uuid4()
    env.owner_sql(
        "INSERT INTO payments (id, tenant_id, party_id, amount, method, source, received_at) "
        "VALUES (:i, :t, :p, 10, 'upi', 'manual', now())",
        i=payment_id, t=ws.tenant_id, p=uuid.UUID(str(party_id)),
    )  # fmt: skip
    return payment_id


def add_credit_note(env, ws, party_id) -> uuid.UUID:
    note_id = uuid.uuid4()
    source = scalar(
        env, "SELECT data_source_id FROM parties WHERE id = :p", p=uuid.UUID(str(party_id))
    )
    env.owner_sql(
        "INSERT INTO credit_notes (id, tenant_id, party_id, data_source_id, number, "
        "amount, issued_on) VALUES (:i, :t, :p, :s, :n, 5, '2026-11-02')",
        i=note_id, t=ws.tenant_id, p=uuid.UUID(str(party_id)), s=source,
        n=f"CN-{note_id.hex[:8]}",
    )  # fmt: skip
    return note_id


def owner_of(env, table, ids) -> set:
    """party_id of every row in ``table`` with one of ``ids`` (as strings)."""
    found = env.owner_sql(
        f"SELECT DISTINCT party_id FROM {table} WHERE id = ANY(:ids)",  # noqa: S608
        ids=[uuid.UUID(str(i)) for i in ids],
    )
    return {str(r[0]) for r in found}


def dump(value) -> str:
    return json.dumps(value, default=str)
