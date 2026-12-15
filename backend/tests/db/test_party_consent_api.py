"""WhatsApp consent: evidence, the phone binding, revocation, and the one code path."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.parties import consent
from app.parties.consent import ConsentFacts
from tests.auth_support import auth_env  # noqa: F401
from tests.db.party_support import (
    E164,
    E164_2,
    PHONE,
    PHONE_2,
    data_source,
    dump,
    error_code,
    events,
    grant,
    ingest,
    make_party,
    party_by_source,
    past,
    patch,
    read,
    row,
    sp,
    team,
)

pytestmark = pytest.mark.db


def test_opt_in_records_evidence_and_ties_it_to_the_phone(auth_env):
    ws, tokens = team(auth_env)
    pid = make_party(auth_env, tokens["owner"], phone=PHONE)["id"]
    at = past(10)
    response = grant(auth_env, tokens["staff"], pid, "customer_reply", at)
    assert response.status_code == 200, response.text
    party = response.json()["party"]
    assert party["can_message"] is True and party["can_message_reason"] is None
    assert (party["whatsapp_opt_in"], party["opt_in_source"]) == (True, "customer_reply")
    assert party["opt_in_at"].startswith(at[:16])
    assert "opt_in_phone" not in response.text
    stored = row(auth_env, pid)
    assert stored["opt_in_phone"] == E164 and stored["opt_in_source"] == "customer_reply"

    (event,) = events(auth_env, ws, "party.opt_in")
    assert event[2]["opt_in_source"] == "customer_reply" and event[2]["whatsapp_opt_in"] is True
    assert event[2]["opt_in_phone"] == "[personal]"
    assert event[3] != ws.user_id  # the acting user is the staff member from the token
    assert event[3] is not None
    assert PHONE not in dump(list(map(str, event)))

    # the same evidence again is a no-op: no second event, no new version
    version = party["version"]
    again = grant(auth_env, tokens["staff"], pid, "customer_reply", at)
    assert again.json()["party"]["version"] == version
    assert len(events(auth_env, ws, "party.opt_in")) == 1


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"source": "signed_form"},
        {"at": "2026-01-01T00:00:00Z"},
        {"source": "form", "at": "2026-01-01T00:00:00Z"},
        {"source": "legacy_unverified", "at": "2026-01-01T00:00:00Z"},
        {"source": "signed_form", "at": "2026-01-01T00:00:00"},
        {"source": "signed_form", "at": "yesterday"},
        {"source": "signed_form", "at": "2999-01-01T00:00:00Z"},
        {"source": "signed_form", "at": "1999-01-01T00:00:00Z"},
        {"source": "signed_form", "at": "2026-01-01T00:00:00Z", "whatsapp_opt_in": True},
        {"source": "signed_form", "at": "2026-01-01T00:00:00Z", "opt_in_phone": "+919999999999"},
    ],
)
def test_opt_in_needs_a_valid_source_and_a_time_not_in_the_future(auth_env, body):
    ws, tokens = team(auth_env)
    pid = make_party(auth_env, tokens["owner"], phone=PHONE)["id"]
    response = auth_env.request("POST", f"/parties/{pid}/opt-in", tokens["owner"], json=body)
    assert response.status_code == 422, response.text
    stored = row(auth_env, pid)
    assert stored["whatsapp_opt_in"] is False and stored["opt_in_source"] is None
    assert events(auth_env, ws, "party.opt_in") == []


def test_a_moment_just_in_the_future_is_refused(auth_env):
    ws, tokens = team(auth_env)
    pid = make_party(auth_env, tokens["owner"], phone=PHONE)["id"]
    future = (datetime.now(UTC) + timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert grant(auth_env, tokens["owner"], pid, at=future).status_code == 422
    assert grant(auth_env, tokens["owner"], pid, at=past(1)).status_code == 200


def test_opt_in_needs_a_phone_and_a_live_party(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    no_phone = make_party(auth_env, owner, "No Phone")["id"]
    response = grant(auth_env, owner, no_phone)
    assert response.status_code == 409 and error_code(response) == "phone_required"
    deleted = make_party(auth_env, owner, "Gone", phone=PHONE)["id"]
    assert auth_env.request("DELETE", f"/parties/{deleted}", owner).status_code == 200
    again = grant(auth_env, owner, deleted)
    assert again.status_code == 409 and error_code(again) == "party_deleted"
    assert grant(auth_env, tokens["staff"], deleted).status_code == 404  # staff cannot see it
    assert row(auth_env, deleted)["whatsapp_opt_in"] is False


def test_consent_cannot_be_set_by_create_patch_or_import(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    for key, value in (("whatsapp_opt_in", True), ("opt_in_source", "signed_form"),
                       ("opt_in_at", "2026-01-01T00:00:00Z"), ("opt_in_phone", E164)):  # fmt: skip
        body = {"name": "F", "phone": PHONE, key: value}
        assert auth_env.request("POST", "/parties", owner, json=body).status_code == 422
    pid = make_party(auth_env, owner, phone=PHONE)["id"]
    assert patch(auth_env, owner, pid, {"whatsapp_opt_in": True}, 1).status_code == 422

    source = data_source(auth_env, ws)
    result = ingest(auth_env, ws, source, [sp("P9", phone=PHONE, whatsapp_opt_in=True)])
    assert result.rejected == 1
    result = ingest(auth_env, ws, source, [sp("P9", phone=PHONE)])
    assert result.created == 1
    imported = row(auth_env, party_by_source(auth_env, ws, "P9"))
    assert imported["whatsapp_opt_in"] is False and imported["opt_in_phone"] is None
    assert row(auth_env, pid)["whatsapp_opt_in"] is False


def test_revoking_consent_is_allowed_to_every_writer_and_keeps_history_in_the_audit_log(auth_env):
    ws, tokens = team(auth_env)
    pid = make_party(auth_env, tokens["owner"], phone=PHONE)["id"]
    assert grant(auth_env, tokens["owner"], pid, "verbal_recorded").status_code == 200
    assert auth_env.request("POST", f"/parties/{pid}/opt-out", tokens["viewer"]).status_code == 403

    revoked = auth_env.request("POST", f"/parties/{pid}/opt-out", tokens["staff"])
    assert revoked.status_code == 200, revoked.text
    party = revoked.json()["party"]
    assert party["can_message"] is False and party["can_message_reason"] == "no_opt_in"
    assert party["whatsapp_opt_in"] is False and party["opt_in_source"] is None
    stored = row(auth_env, pid)
    assert (stored["opt_in_source"], stored["opt_in_at"], stored["opt_in_phone"]) == (None,) * 3

    (_, out) = events(auth_env, ws, "party.opt_%")
    assert out[0] == "party.opt_out" and out[1]["opt_in_source"] == "verbal_recorded"
    assert out[2] == {"whatsapp_opt_in": False} and out[3] is not None

    # revoking twice, or for a party that never opted in, is a no-op: no event
    again = auth_env.request("POST", f"/parties/{pid}/opt-out", tokens["accountant"])
    assert again.status_code == 200
    never = make_party(auth_env, tokens["owner"], "Never")["id"]
    assert auth_env.request("POST", f"/parties/{never}/opt-out", tokens["owner"]).status_code == 200
    assert len(events(auth_env, ws, "party.opt_%")) == 2
    # and a new consent needs fresh evidence
    assert grant(auth_env, tokens["owner"], pid).json()["party"]["can_message"] is True


def test_a_changed_phone_ends_the_consent_through_the_api(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    pid = make_party(auth_env, owner, phone=PHONE)["id"]
    assert grant(auth_env, owner, pid).json()["party"]["can_message"] is True
    changed = patch(auth_env, owner, pid, {"phone": PHONE_2}, 2)
    assert changed.status_code == 200
    party = changed.json()["party"]
    assert party["can_message"] is False and party["can_message_reason"] == "phone_changed"
    assert party["whatsapp_opt_in"] is True  # the evidence is kept, but it does not count
    assert row(auth_env, pid)["opt_in_phone"] == E164
    # fresh consent for the new number works
    fresh = grant(auth_env, owner, pid)
    assert fresh.json()["party"]["can_message"] is True
    assert row(auth_env, pid)["opt_in_phone"] == E164_2
    # a do-not-remind flag beats consent
    flagged = patch(auth_env, owner, pid, {"do_not_remind": True}, fresh.json()["party"]["version"])
    assert flagged.json()["party"]["can_message_reason"] == "do_not_remind"


def test_a_phone_changed_by_an_import_ends_the_consent(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    source = data_source(auth_env, ws)
    ingest(auth_env, ws, source, [sp("P1", phone=PHONE)])
    pid = party_by_source(auth_env, ws, "P1")
    assert grant(auth_env, owner, pid).json()["party"]["can_message"] is True
    ingest(auth_env, ws, source, [sp("P1", phone=PHONE, name="Renamed Traders")])
    assert read(auth_env, owner, pid)["can_message"] is True  # unrelated change: still consented
    result = ingest(auth_env, ws, source, [sp("P1", phone=PHONE_2, name="Renamed Traders")])
    assert result.updated == 1
    party = read(auth_env, owner, pid)
    assert party["phone"] == E164_2 and party["can_message"] is False
    assert party["can_message_reason"] == "phone_changed"
    assert party["whatsapp_opt_in"] is True and party["opt_in_source"] == "signed_form"


def test_legacy_consent_is_never_good_enough(auth_env):
    ws, tokens = team(auth_env)
    pid = make_party(auth_env, tokens["owner"], phone=PHONE)["id"]
    auth_env.owner_sql(
        "UPDATE parties SET whatsapp_opt_in = true, opt_in_source = 'legacy_unverified', "
        "opt_in_at = now() WHERE id = :i", i=uuid.UUID(pid),
    )  # fmt: skip
    party = read(auth_env, tokens["owner"], pid)
    assert party["whatsapp_opt_in"] is True and party["can_message"] is False
    assert party["can_message_reason"] == "phone_changed"


def _matrix_rows():
    for phone in (None, E164, E164_2):
        for opted in (False, True):
            for bound in (None, E164, E164_2):
                for flagged in (False, True):
                    for deleted in (False, True):
                        yield phone, opted, bound, flagged, deleted


def test_the_sql_filter_agrees_with_the_python_rule_for_every_combination(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    source = data_source(auth_env, ws, "manual")
    expected: dict[str, bool] = {}
    for index, (phone, opted, bound, flagged, deleted) in enumerate(_matrix_rows()):
        party_id = uuid.uuid4()
        auth_env.owner_sql(
            "INSERT INTO parties (id, tenant_id, data_source_id, name, phone_e164, "
            "whatsapp_opt_in, opt_in_source, opt_in_at, opt_in_phone, do_not_remind, deleted_at) "
            "VALUES (:i, :t, :s, :n, :p, :o, CASE WHEN :o THEN 'signed_form' END, "
            "CASE WHEN :o THEN now() END, :b, :f, CASE WHEN :d THEN now() END)",
            i=party_id, t=ws.tenant_id, s=source, n=f"m{index:03d}", p=phone, o=opted,
            b=bound, f=flagged, d=deleted,
        )  # fmt: skip
        decision = consent.can_message(ConsentFacts(deleted, phone, opted, bound, flagged))
        expected[str(party_id)] = decision.allowed
    assert len(expected) == 3 * 2 * 3 * 2 * 2

    def ids(query):
        path = f"/parties?include_deleted=true&limit=100&{query}"
        response = auth_env.request("GET", path, owner)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["next_cursor"] is None
        return {item["id"]: item["can_message"] for item in body["items"]}

    everything = ids("")
    assert everything == expected  # the API view uses the Python rule
    assert set(ids("can_message=true")) == {k for k, v in expected.items() if v}
    assert set(ids("can_message=false")) == {k for k, v in expected.items() if not v}
