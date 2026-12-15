"""Parties and the P6 import: who owns which field, delete rules, and merges seen by an import."""

from __future__ import annotations

import pytest

from tests.auth_support import auth_env  # noqa: F401
from tests.db.party_support import (
    E164_2,
    GSTIN,
    GSTIN_2,
    PHONE,
    PHONE_2,
    add_invoice,
    counts,
    data_source,
    error_code,
    events,
    grant,
    ingest,
    make_party,
    merge,
    owner_of,
    party_by_source,
    patch,
    read,
    row,
    scalar,
    si,
    sp,
    team,
)

pytestmark = pytest.mark.db

SOURCE_OWNED = {
    "name": "Changed Traders",
    "phone": PHONE_2,
    "email": "changed@example.invalid",
    "gstin": GSTIN_2,
    "credit_days": 99,
}
PLATFORM_OWNED = {"notes": "pays late", "tags": ["vip", "north"], "language": "hi",
                  "do_not_remind": True}  # fmt: skip


def imported(auth_env):
    ws, tokens = team(auth_env)
    source = data_source(auth_env, ws)
    full = sp("P1", phone=PHONE, email="old@example.invalid", gstin=GSTIN, credit_days=30)
    assert ingest(auth_env, ws, source, [full]).created == 1
    return ws, tokens, source, party_by_source(auth_env, ws, "P1")


@pytest.mark.parametrize("field", sorted(SOURCE_OWNED))
def test_source_owned_fields_of_an_imported_party_are_read_only(auth_env, field):
    ws, tokens, _, pid = imported(auth_env)
    before = row(auth_env, pid)
    body = {field: SOURCE_OWNED[field]}
    response = patch(auth_env, tokens["owner"], pid, body, before["version"])
    assert response.status_code == 409, response.text
    assert error_code(response) == "managed_by_source"
    assert row(auth_env, pid) == before  # nothing changed, version included
    assert events(auth_env, ws, "party.updated") == []
    assert read(auth_env, tokens["owner"], pid)["managed_by_source"] is True


def test_a_mixed_edit_changes_nothing_when_one_field_is_source_owned(auth_env):
    ws, tokens, _, pid = imported(auth_env)
    before = row(auth_env, pid)
    body = {"notes": "ok", "name": "Changed Traders"}
    response = patch(auth_env, tokens["owner"], pid, body, before["version"])
    assert response.status_code == 409
    assert row(auth_env, pid) == before


def test_platform_owned_fields_are_editable_on_an_imported_party_and_survive_an_import(auth_env):
    ws, tokens, source, pid = imported(auth_env)
    owner = tokens["owner"]
    version = read(auth_env, owner, pid)["version"]
    response = patch(auth_env, owner, pid, PLATFORM_OWNED, version)
    assert response.status_code == 200, response.text
    assert grant(auth_env, owner, pid).status_code == 200
    kept = row(auth_env, pid)

    changed = sp("P1", phone=PHONE, email="new@example.invalid", gstin=GSTIN, credit_days=45,
                 name="Imported Rename")  # fmt: skip
    assert counts(ingest(auth_env, ws, source, [changed])) == (0, 1, 0, 0)
    after = row(auth_env, pid)
    assert (after["name"], after["email"], after["credit_days"]) == (
        "Imported Rename", "new@example.invalid", 45,
    )
    for column in ("notes", "tags", "language", "do_not_remind", "whatsapp_opt_in",
                   "opt_in_source", "opt_in_at", "opt_in_phone"):  # fmt: skip
        assert after[column] == kept[column], column
    assert after["version"] > kept["version"]  # the trigger bumps on imports too
    party = read(auth_env, owner, pid)
    assert party["tags"] == ["vip", "north"] and party["do_not_remind"] is True


def test_the_same_edit_works_on_a_manual_party_and_an_equal_value_is_not_an_edit(auth_env):
    ws, tokens, _, pid = imported(auth_env)
    owner = tokens["owner"]
    manual = make_party(auth_env, owner, "Manual Traders", phone=PHONE, credit_days=10)
    response = patch(auth_env, owner, manual["id"], {**SOURCE_OWNED}, 1)
    assert response.status_code == 200, response.text
    party = response.json()["party"]
    assert (party["name"], party["phone"], party["credit_days"]) == ("Changed Traders", E164_2, 99)
    assert party["managed_by_source"] is False
    # an imported party: sending the value it already has changes nothing and is not refused
    current = read(auth_env, owner, pid)
    same = patch(auth_env, owner, pid, {"name": current["name"], "credit_days": 30},
                 current["version"])  # fmt: skip
    assert same.status_code == 200 and same.json()["party"]["version"] == current["version"]


def test_a_party_of_a_manual_kind_source_is_editable_even_with_a_source_id(auth_env):
    ws, tokens = team(auth_env)
    source = data_source(auth_env, ws, "manual")
    ingest(auth_env, ws, source, [sp("M1", phone=PHONE)])
    pid = party_by_source(auth_env, ws, "M1")
    response = patch(auth_env, tokens["owner"], pid, {"name": "Edited"}, 1)
    assert response.status_code == 200 and response.json()["party"]["managed_by_source"] is False


def test_created_parties_share_one_manual_source_per_tenant(auth_env):
    ws, tokens = team(auth_env)
    for name in ("A", "B", "C"):
        make_party(auth_env, tokens["owner"], name)
    sources = auth_env.owner_sql(
        "SELECT count(DISTINCT data_source_id) FROM parties WHERE tenant_id = :t", t=ws.tenant_id
    )
    assert sources[0][0] == 1
    kinds = auth_env.owner_sql(
        "SELECT kind FROM data_sources WHERE tenant_id = :t AND kind = 'manual'", t=ws.tenant_id
    )
    assert len(kinds) == 1
    other_ws, other_tokens = team(auth_env)
    make_party(auth_env, other_tokens["owner"], "A")
    assert scalar(auth_env, "SELECT count(*) FROM data_sources WHERE kind = 'manual' "
                  "AND tenant_id = :t", t=other_ws.tenant_id) == 1  # fmt: skip


# ----- delete -----


@pytest.mark.parametrize("status", ["open", "partial", "disputed"])
def test_delete_is_refused_while_an_invoice_is_open_partial_or_disputed(auth_env, status):
    ws, tokens = team(auth_env)
    pid = make_party(auth_env, tokens["owner"])["id"]
    add_invoice(auth_env, ws, pid, "paid")
    add_invoice(auth_env, ws, pid, status)
    response = auth_env.request("DELETE", f"/parties/{pid}", tokens["owner"])
    assert response.status_code == 409 and error_code(response) == "has_open_invoices"
    assert row(auth_env, pid)["deleted_at"] is None
    assert events(auth_env, ws, "party.deleted") == []


@pytest.mark.parametrize("status", ["paid", "written_off", "cancelled"])
def test_delete_is_allowed_when_every_invoice_is_settled(auth_env, status):
    ws, tokens = team(auth_env)
    pid = make_party(auth_env, tokens["owner"])["id"]
    add_invoice(auth_env, ws, pid, status)
    add_invoice(auth_env, ws, pid, "open", deleted=True)  # a deleted invoice does not count
    assert auth_env.request("DELETE", f"/parties/{pid}", tokens["owner"]).status_code == 200
    assert row(auth_env, pid)["deleted_at"] is not None


def test_an_import_never_resurrects_a_deleted_party(auth_env):
    ws, tokens, source, pid = imported(auth_env)
    owner = tokens["owner"]
    assert auth_env.request("DELETE", f"/parties/{pid}", owner).status_code == 200
    deleted = row(auth_env, pid)
    result = ingest(auth_env, ws, source, [sp("P1", phone=PHONE, name="Imported Rename")])
    assert result.created == 0 and result.updated == 0
    after = row(auth_env, pid)
    assert after["deleted_at"] is not None and after["name"] == deleted["name"]
    assert after["version"] == deleted["version"]
    # only an explicit restore brings it back; the next import then updates it again
    assert auth_env.request("POST", f"/parties/{pid}/restore", owner).status_code == 200
    result = ingest(auth_env, ws, source, [sp("P1", phone=PHONE, name="Imported Rename")])
    assert result.updated == 1 and row(auth_env, pid)["name"] == "Imported Rename"


def test_a_party_missing_from_its_source_says_so(auth_env):
    ws, tokens, source, pid = imported(auth_env)
    ingest(auth_env, ws, source, [sp("P2")], snapshot=True)
    assert read(auth_env, tokens["owner"], pid)["missing_from_source"] is True
    ingest(auth_env, ws, source, [sp("P1", phone=PHONE, email="old@example.invalid",
                                     gstin=GSTIN, credit_days=30)], snapshot=True)  # fmt: skip
    assert read(auth_env, tokens["owner"], pid)["missing_from_source"] is False


# ----- D4b: an import after a merge -----


def test_an_import_after_a_merge_lands_on_the_survivor_and_does_not_move_back(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    source = data_source(auth_env, ws)
    batch = [sp("P1", name="Old Duplicate"), sp("P2", name="Real Customer"),
             si("I1", "P1"), si("I2", "P2")]  # fmt: skip
    assert counts(ingest(auth_env, ws, source, batch)) == (4, 0, 0, 0)
    merged_party = party_by_source(auth_env, ws, "P1")
    survivor = party_by_source(auth_env, ws, "P2")
    invoices = auth_env.owner_sql("SELECT id FROM invoices WHERE tenant_id = :t", t=ws.tenant_id)
    ids = [r[0] for r in invoices]

    response = merge(auth_env, owner, survivor, [merged_party])
    assert response.status_code == 200, response.text
    assert response.json()["moved"] == {"invoices": 1, "payments": 0, "credit_notes": 0}
    assert owner_of(auth_env, "invoices", ids) == {str(survivor)}

    # the source keeps sending the OLD ids: the unchanged file changes nothing and moves nothing
    assert counts(ingest(auth_env, ws, source, batch)) == (0, 0, 4, 0)
    assert owner_of(auth_env, "invoices", ids) == {str(survivor)}
    again = ingest(auth_env, ws, source, batch)
    assert counts(again) == (0, 0, 4, 0)
    assert owner_of(auth_env, "invoices", ids) == {str(survivor)}

    # a NEW invoice for the merged party's source id lands on the survivor
    third = ingest(auth_env, ws, source, [si("I3", "P1")])
    assert counts(third) == (1, 0, 0, 0)
    # and a CHANGED invoice of the merged party stays on the survivor
    changed = ingest(auth_env, ws, source, [si("I1", "P1", pending_amount="40.00",
                                               status="partial")])  # fmt: skip
    assert counts(changed) == (0, 1, 0, 0)
    assert scalar(auth_env, "SELECT count(*) FROM invoices WHERE party_id = :p",
                  p=survivor) == 3  # fmt: skip
    assert scalar(auth_env, "SELECT count(*) FROM invoices WHERE party_id = :p",
                  p=merged_party) == 0  # fmt: skip
    # the merged party is still hidden and its own record is not resurrected by the import
    assert row(auth_env, merged_party)["deleted_at"] is not None
    assert row(auth_env, merged_party)["merged_into_id"] == survivor
    assert events(auth_env, ws, "party.merged")[0][0] == "party.merged"
