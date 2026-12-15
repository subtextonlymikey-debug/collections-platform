"""Merging and de-duplicating parties: rules, safety and concurrency."""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.parties import service
from app.parties.service import Actor
from tests.auth_support import auth_env  # noqa: F401
from tests.db.party_support import (
    GSTIN,
    GSTIN_2,
    PERSONAL,
    PHONE,
    PHONE_2,
    add_credit_note,
    add_invoice,
    add_payment,
    dump,
    error_code,
    events,
    grant,
    make_party,
    merge,
    owner_of,
    patch,
    read,
    row,
    scalar,
    team,
)

pytestmark = pytest.mark.db


def trio(env, owner):
    survivor = make_party(env, owner, "Survivor Ltd", phone=PHONE, credit_days=15,
                          notes="survivor note", tags=["a"])["id"]  # fmt: skip
    one = make_party(env, owner, "Dup One", phone=PHONE, tags=["b"], notes="one note")["id"]
    two = make_party(env, owner, "Dup Two", phone=PHONE, tags=["a", "c"])["id"]
    assert patch(env, owner, one, {"do_not_remind": True}, 1).status_code == 200
    assert grant(env, owner, one).status_code == 200  # consent given to the duplicate only
    return survivor, one, two


def test_merge_moves_everything_and_applies_the_survivor_rules(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    survivor, one, two = trio(auth_env, owner)
    invoices = [add_invoice(auth_env, ws, p) for p in (one, one, two, survivor)]
    payments = [add_payment(auth_env, ws, one)]
    notes = [add_credit_note(auth_env, ws, two)]
    before = row(auth_env, survivor)

    response = merge(auth_env, tokens["accountant"], survivor, [one, two])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["moved"] == {"invoices": 3, "payments": 1, "credit_notes": 1}
    assert body["merged_ids"] == sorted([one, two])
    party = body["party"]
    assert party["id"] == survivor and party["version"] > before["version"]
    assert response.headers["etag"] == f'"{party["version"]}"'
    assert party["do_not_remind"] is True  # any party had it
    assert party["tags"][0] == "a" and set(party["tags"]) == {"a", "b", "c"}
    assert party["notes"].startswith("survivor note") and "one note" in party["notes"]
    assert party["credit_days"] == 15 and party["phone"] == before["phone_e164"]
    # consent is never inherited, not even for the same phone number
    assert party["whatsapp_opt_in"] is False and party["can_message"] is False
    assert party["can_message_reason"] == "no_opt_in"

    # everything moved, nothing deleted
    assert owner_of(auth_env, "invoices", invoices) == {survivor}
    assert owner_of(auth_env, "payments", payments) == {survivor}
    assert owner_of(auth_env, "credit_notes", notes) == {survivor}
    assert scalar(auth_env, "SELECT count(*) FROM parties WHERE tenant_id = :t",
                  t=ws.tenant_id) == 3  # fmt: skip
    for merged in (one, two):
        stored = row(auth_env, merged)
        assert stored["deleted_at"] is not None and str(stored["merged_into_id"]) == survivor
    assert row(auth_env, one)["whatsapp_opt_in"] is True  # the merged row's history is intact
    listed = auth_env.request("GET", "/parties", owner).json()["items"]
    assert [item["id"] for item in listed] == [survivor]

    (event,) = events(auth_env, ws, "party.merged")
    assert event[1] is None and str(event[4]) == survivor
    assert event[3] is not None and event[3] != ws.user_id  # the accountant, not the owner
    assert event[2]["survivor_id"] == survivor and event[2]["merged_ids"] == sorted([one, two])
    assert event[2]["moved"] == {"invoices": 3, "payments": 1, "credit_notes": 1}
    for secret in (*PERSONAL, "Survivor", "Dup One", "Dup Two", "survivor note", "one note"):
        assert secret not in dump(list(map(str, event)))
    # the survivor's own changes are part of the one event: no extra update event
    assert [e[0] for e in events(auth_env, ws, "party.updated")] == ["party.updated"]


def test_the_survivors_consent_stays_exactly_as_it_was(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    survivor, one, two = trio(auth_env, owner)
    assert grant(auth_env, owner, survivor, "customer_reply").status_code == 200
    before = row(auth_env, survivor)
    assert merge(auth_env, owner, survivor, [one, two]).status_code == 200
    after = row(auth_env, survivor)
    for column in ("whatsapp_opt_in", "opt_in_source", "opt_in_at", "opt_in_phone",
                   "phone_e164", "credit_days", "name", "email", "gstin"):  # fmt: skip
        assert after[column] == before[column], column
    # do_not_remind came from the duplicate, so the survivor may not be messaged any more
    assert read(auth_env, owner, survivor)["can_message_reason"] == "do_not_remind"


def test_a_party_of_another_tenant_in_the_list_is_refused_and_nothing_changes(auth_env):
    ws_a, tokens_a = team(auth_env)
    ws_b, tokens_b = team(auth_env)
    mine = make_party(auth_env, tokens_a["owner"], "Mine", phone=PHONE)["id"]
    extra = make_party(auth_env, tokens_a["owner"], "Extra", phone=PHONE)["id"]
    theirs = make_party(auth_env, tokens_b["owner"], "Theirs", phone=PHONE)["id"]
    invoices = [add_invoice(auth_env, ws_a, extra), add_invoice(auth_env, ws_b, theirs)]
    snapshot = [row(auth_env, p) for p in (mine, extra, theirs)]
    response = merge(auth_env, tokens_a["owner"], mine, [extra, theirs])
    assert response.status_code == 404 and error_code(response) == "not_found"
    assert [row(auth_env, p) for p in (mine, extra, theirs)] == snapshot
    assert owner_of(auth_env, "invoices", invoices) == {extra, theirs}
    assert events(auth_env, ws_a, "party.merged") == []


@pytest.mark.parametrize(
    "case",
    ["self", "repeat", "empty", "too_many", "bad_id", "unknown_field", "missing_survivor"],
)
def test_bad_merge_requests_are_refused_and_change_nothing(auth_env, case):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    a = make_party(auth_env, owner, "A")["id"]
    b = make_party(auth_env, owner, "B")["id"]
    bodies = {
        "self": {"survivor_id": a, "merge_ids": [a]},
        "repeat": {"survivor_id": a, "merge_ids": [b, b]},
        "empty": {"survivor_id": a, "merge_ids": []},
        "too_many": {"survivor_id": a, "merge_ids": [b] * 51},
        "bad_id": {"survivor_id": a, "merge_ids": ["nope"]},
        "unknown_field": {"survivor_id": a, "merge_ids": [b], "tenant_id": a},
        "missing_survivor": {"merge_ids": [b]},
    }
    response = auth_env.request("POST", "/parties/merge", owner, json=bodies[case])
    assert response.status_code == 422, response.text
    assert row(auth_env, a)["version"] == 1 and row(auth_env, b)["deleted_at"] is None
    assert events(auth_env, ws, "party.merged") == []


def test_an_unknown_or_deleted_party_cannot_be_merged(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    a = make_party(auth_env, owner, "A")["id"]
    b = make_party(auth_env, owner, "B")["id"]
    gone = make_party(auth_env, owner, "Gone")["id"]
    assert auth_env.request("DELETE", f"/parties/{gone}", owner).status_code == 200
    unknown = merge(auth_env, owner, a, ["00000000-0000-4000-8000-000000000001"])
    assert unknown.status_code == 404
    deleted = merge(auth_env, owner, a, [b, gone])
    assert deleted.status_code == 409 and error_code(deleted) == "party_deleted"
    assert row(auth_env, b)["deleted_at"] is None
    assert merge(auth_env, owner, gone, [a]).status_code == 409


def test_merging_again_never_builds_a_chain_and_a_merged_party_stays_merged(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    a, b, c = (make_party(auth_env, owner, name)["id"] for name in ("A", "B", "C"))
    assert merge(auth_env, owner, b, [a]).status_code == 200
    assert merge(auth_env, owner, c, [b]).status_code == 200
    for old in (a, b):
        assert str(row(auth_env, old)["merged_into_id"]) == c  # one step to the survivor
    restore = auth_env.request("POST", f"/parties/{a}/restore", owner)
    assert restore.status_code == 409 and error_code(restore) == "merged_party"
    edit = patch(auth_env, owner, a, {"notes": "x"}, row(auth_env, a)["version"])
    assert edit.status_code == 409 and error_code(edit) == "party_deleted"
    assert row(auth_env, a)["deleted_at"] is not None


# ----- duplicates -----


def test_duplicate_groups_with_the_reason(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    p1 = make_party(auth_env, owner, "Acme Traders", phone=PHONE, gstin=GSTIN)["id"]
    p2 = make_party(auth_env, owner, "ACME TRADERS", phone=PHONE_2, gstin=GSTIN_2)["id"]
    p3 = make_party(auth_env, owner, "Phone Twin", phone=PHONE)["id"]
    p4 = make_party(auth_env, owner, "Gstin Twin", gstin=GSTIN_2)["id"]
    make_party(auth_env, owner, "Solo")

    def groups(query=""):
        response = auth_env.request("GET", f"/parties/duplicates{query}", tokens["viewer"])
        assert response.status_code == 200, response.text
        return response.json()

    found = {(g["reason"], tuple(g["party_ids"])) for g in groups()["groups"]}
    assert found == {
        ("phone", tuple(sorted([p1, p3]))),
        ("gstin", tuple(sorted([p2, p4]))),
        ("name", tuple(sorted([p1, p2]))),
    }
    assert [g["reason"] for g in groups()["groups"]] == ["phone", "gstin", "name"]
    assert [g["reason"] for g in groups("?reason=phone")["groups"]] == ["phone"]
    limited = groups("?limit=1")
    assert len(limited["groups"]) == 1 and limited["truncated"] is True
    assert groups()["truncated"] is False
    assert PHONE not in dump(groups()) and "Acme" not in dump(groups())  # ids and reasons only
    # a deleted party is not a candidate
    assert auth_env.request("DELETE", f"/parties/{p3}", owner).status_code == 200
    assert [g["reason"] for g in groups()["groups"]] == ["gstin", "name"]
    for query in ("?q=x", "?reason=email", "?limit=0", "?limit=101", "?limit=1&limit=2"):
        assert auth_env.request("GET", f"/parties/duplicates{query}", owner).status_code == 422


def test_duplicates_never_cross_tenants(auth_env):
    ws_a, tokens_a = team(auth_env)
    ws_b, tokens_b = team(auth_env)
    make_party(auth_env, tokens_a["owner"], "Same Name", phone=PHONE)
    make_party(auth_env, tokens_b["owner"], "Same Name", phone=PHONE)
    response = auth_env.request("GET", "/parties/duplicates", tokens_a["owner"])
    assert response.json() == {"groups": [], "truncated": False}


# ----- concurrency: real threads against the real database -----


def run_together(jobs):
    barrier = threading.Barrier(len(jobs))

    def go(job):
        barrier.wait(timeout=30)
        try:
            return "ok", job()
        except Exception as error:  # the outcome is what the test inspects
            return getattr(error, "code", type(error).__name__), error

    with ThreadPoolExecutor(len(jobs)) as pool:
        futures = [pool.submit(go, job) for job in jobs]
        return [future.result(timeout=120) for future in futures]  # a deadlock fails here


def do_merge(env, ws, survivor, others):
    ids = [uuid.UUID(str(o)) for o in others]
    return lambda: service.transact(
        env.database.app_engine, ws.tenant_id,
        lambda session: service.merge_parties(
            session, ws.tenant_id, uuid.UUID(str(survivor)), ids, Actor(ws.user_id)
        ),
    )  # fmt: skip


def count(env, sql, ws):
    return scalar(env, sql, t=ws.tenant_id)


def assert_consistent(env, ws):
    """No half-merge: merged iff deleted, every invoice on a live party, no chains."""
    assert count(env, "SELECT count(*) FROM parties WHERE tenant_id = :t "
                 "AND merged_into_id IS NOT NULL AND deleted_at IS NULL", ws) == 0  # fmt: skip
    assert count(env, "SELECT count(*) FROM invoices i JOIN parties p ON p.id = i.party_id "
                 "WHERE i.tenant_id = :t AND p.deleted_at IS NOT NULL", ws) == 0  # fmt: skip
    assert count(env, "SELECT count(*) FROM parties WHERE tenant_id = :t AND merged_into_id IN "
                 "(SELECT id FROM parties WHERE merged_into_id IS NOT NULL)", ws) == 0  # fmt: skip


def test_overlapping_merges_run_together_without_deadlock_or_half_merge(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    ids = {name: make_party(auth_env, owner, name)["id"] for name in ("S1", "X", "Y", "S2", "Z")}
    for name, count in (("S1", 1), ("X", 1), ("Y", 2), ("S2", 1), ("Z", 1)):
        for _ in range(count):
            add_invoice(auth_env, ws, ids[name])
    results = run_together([
        do_merge(auth_env, ws, ids["S1"], [ids["X"], ids["Y"]]),
        do_merge(auth_env, ws, ids["S2"], [ids["Y"], ids["Z"]]),
    ])  # fmt: skip
    outcomes = sorted(code for code, _ in results)
    assert outcomes == ["ok", "party_deleted"], outcomes
    assert scalar(auth_env, "SELECT count(*) FROM invoices WHERE tenant_id = :t",
                  t=ws.tenant_id) == 6  # fmt: skip
    assert scalar(auth_env, "SELECT count(*) FROM parties WHERE tenant_id = :t AND "
                  "deleted_at IS NULL", t=ws.tenant_id) == 3  # fmt: skip
    assert len(events(auth_env, ws, "party.merged")) == 1
    assert_consistent(auth_env, ws)


def test_the_same_merge_sent_twice_at_once_happens_once(auth_env):
    ws, tokens = team(auth_env)
    a = make_party(auth_env, tokens["owner"], "A")["id"]
    b = make_party(auth_env, tokens["owner"], "B")["id"]
    add_invoice(auth_env, ws, b)
    results = run_together([do_merge(auth_env, ws, a, [b]), do_merge(auth_env, ws, a, [b])])
    assert sorted(code for code, _ in results) == ["ok", "party_deleted"]
    assert len(events(auth_env, ws, "party.merged")) == 1
    assert_consistent(auth_env, ws)


def test_an_edit_and_a_merge_at_the_same_time_never_deadlock_or_lose_the_merge(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    for round_number in range(3):
        survivor = make_party(auth_env, owner, f"S{round_number}")["id"]
        other = make_party(auth_env, owner, f"O{round_number}", notes="other note")["id"]
        add_invoice(auth_env, ws, other)

        def edit(survivor=survivor):
            return service.transact(
                auth_env.database.app_engine, ws.tenant_id,
                lambda session: service.update_party(
                    session, ws.tenant_id, uuid.UUID(survivor), expected_version=1,
                    values={"notes": "edited"}, actor=Actor(ws.user_id), can_see_deleted=True,
                ),
            )  # fmt: skip

        results = run_together([edit, do_merge(auth_env, ws, survivor, [other])])
        by_code = {code for code, _ in results}
        # a stale edit is the only refusal allowed
        assert by_code <= {"ok", "StaleVersion"}, by_code
        merged = read(auth_env, owner, survivor)
        assert "other note" in merged["notes"]  # the merge is never lost
        assert row(auth_env, other)["deleted_at"] is not None
        assert scalar(auth_env, "SELECT count(*) FROM invoices WHERE party_id = :p",
                      p=uuid.UUID(survivor)) == 1  # fmt: skip
    assert_consistent(auth_env, ws)
