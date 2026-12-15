"""P7 party endpoints against a real PostgreSQL: round trip, ETags, no-op, hostile input, roles
and tenant isolation (IDOR) for every endpoint."""

from __future__ import annotations

import uuid

import pytest

from app.parties.query import encode_cursor
from tests.auth_support import auth_env  # noqa: F401
from tests.db.party_support import (
    E164,
    GSTIN,
    PERSONAL,
    PHONE,
    PHONE_2,
    dump,
    error_code,
    events,
    grant,
    make_party,
    merge,
    patch,
    read,
    row,
    scalar,
    team,
)
from tests.db.test_auth_api import make_key

pytestmark = pytest.mark.db


def test_create_read_update_delete_restore_round_trip(auth_env):
    ws, tokens = team(auth_env)
    owner, staff = tokens["owner"], tokens["staff"]

    created = auth_env.request(
        "POST", "/parties", staff,
        json={"name": "  Sharma   Traders ", "phone": "98765 43210", "credit_days": 45,
              "email": "Accounts@Sharma.EXAMPLE", "gstin": GSTIN, "tags": ["VIP"]},
    )  # fmt: skip
    assert created.status_code == 201, created.text
    party = created.json()["party"]
    assert created.headers["etag"] == '"1"'
    assert (party["name"], party["phone"], party["version"]) == ("Sharma Traders", E164, 1)
    assert (party["email"], party["gstin"], party["tags"]) == (
        "accounts@sharma.example", GSTIN, ["vip"],
    )
    assert party["can_message"] is False and party["can_message_reason"] == "no_opt_in"
    assert party["managed_by_source"] is False and party["missing_from_source"] is False
    assert party["whatsapp_opt_in"] is False and party["merged_into_id"] is None
    assert "source_hash" not in created.text and "opt_in_phone" not in created.text
    pid = party["id"]

    got = auth_env.request("GET", f"/parties/{pid}", tokens["viewer"])
    assert got.status_code == 200 and got.headers["etag"] == '"1"'
    assert got.json()["party"] == party

    listing = auth_env.request("GET", "/parties", tokens["viewer"]).json()
    assert [item["id"] for item in listing["items"]] == [pid] and listing["next_cursor"] is None

    updated = patch(auth_env, staff, pid, {"notes": "pays on 5th", "do_not_remind": True}, 1)
    assert updated.status_code == 200, updated.text
    assert updated.headers["etag"] == '"2"'
    assert updated.json()["party"]["version"] == 2
    assert updated.json()["party"]["can_message_reason"] == "no_opt_in"

    deleted = auth_env.request("DELETE", f"/parties/{pid}", staff)
    assert deleted.status_code == 200 and deleted.json()["party"]["deleted_at"] is not None
    # hidden from lists and from a staff user; visible to owner and accountant
    assert auth_env.request("GET", "/parties", owner).json()["items"] == []
    assert auth_env.request("GET", f"/parties/{pid}", staff).status_code == 404
    as_owner = auth_env.request("GET", f"/parties/{pid}", owner)
    assert as_owner.json()["party"]["can_message_reason"] == "deleted"
    with_deleted = auth_env.request("GET", "/parties?include_deleted=true", tokens["accountant"])
    assert [item["id"] for item in with_deleted.json()["items"]] == [pid]
    assert auth_env.request("GET", "/parties?include_deleted=true", staff).status_code == 403
    viewer_list = auth_env.request("GET", "/parties?include_deleted=true", tokens["viewer"])
    assert viewer_list.status_code == 403
    assert patch(auth_env, owner, pid, {"notes": "x"}, 3).status_code == 409
    assert error_code(patch(auth_env, owner, pid, {"notes": "x"}, 3)) == "party_deleted"
    assert auth_env.request("DELETE", f"/parties/{pid}", owner).status_code == 409

    # staff cannot see a deleted party, so cannot restore it either
    assert auth_env.request("POST", f"/parties/{pid}/restore", staff).status_code == 404
    restored = auth_env.request("POST", f"/parties/{pid}/restore", owner)
    assert restored.status_code == 200 and restored.json()["party"]["deleted_at"] is None
    assert error_code(auth_env.request("POST", f"/parties/{pid}/restore", owner)) == "not_deleted"
    assert [i["id"] for i in auth_env.request("GET", "/parties", owner).json()["items"]] == [pid]

    actions = [e[0] for e in events(auth_env, ws, "party.%")]
    assert actions == ["party.created", "party.updated", "party.deleted", "party.restored"]


def test_if_match_rules(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    party = make_party(auth_env, owner)
    pid = party["id"]

    missing = auth_env.request("PATCH", f"/parties/{pid}", owner, json={"notes": "x"})
    assert missing.status_code == 428 and error_code(missing) == "precondition_required"
    for bad in ('"abc"', "", "W/", '"1" "2"'):
        response = auth_env.request(
            "PATCH", f"/parties/{pid}", owner, json={"notes": "x"}, headers={"If-Match": bad}
        )
        assert response.status_code in (422, 428), bad

    assert patch(auth_env, owner, pid, {"notes": "first"}, 1).status_code == 200
    stale = patch(auth_env, owner, pid, {"notes": "second"}, 1)
    assert stale.status_code == 412 and error_code(stale) == "precondition_failed"
    assert stale.headers["etag"] == '"2"'
    assert read(auth_env, owner, pid)["notes"] == "first"  # the stale edit changed nothing
    # a stale no-op is refused too: the client must re-read
    assert patch(auth_env, owner, pid, {}, 1).status_code == 412
    assert patch(auth_env, owner, pid, {"notes": "second"}, 2).status_code == 200


def test_a_no_op_update_writes_no_event_and_keeps_the_version(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    pid = make_party(auth_env, owner, phone=PHONE, tags=["a"])["id"]
    assert patch(auth_env, owner, pid, {"notes": "x"}, 1).status_code == 200
    before = len(events(auth_env, ws, "party.%"))

    same = patch(auth_env, owner, pid, {"notes": "x", "tags": ["a"], "phone": "98765 43210"}, 2)
    assert same.status_code == 200 and same.json()["party"]["version"] == 2
    assert same.headers["etag"] == '"2"'
    assert patch(auth_env, owner, pid, {}, 2).json()["party"]["version"] == 2
    assert len(events(auth_env, ws, "party.%")) == before
    assert scalar(auth_env, "SELECT version FROM parties WHERE id = :i",
                  i=uuid.UUID(pid)) == 2  # fmt: skip


def test_events_hold_only_the_changed_fields_and_no_personal_data(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    party = make_party(auth_env, owner, "Secret Traders", phone=PHONE, notes="private note")
    pid = party["id"]
    response = patch(
        auth_env, owner, pid,
        {"name": "Secret Traders Ltd", "phone": PHONE_2, "credit_days": 10,
         "notes": "private note"},
        1,
    )  # fmt: skip
    assert response.status_code == 200
    created, updated = events(auth_env, ws, "party.%")
    assert created[1] is None
    assert created[2] == {"name": "[personal]", "phone": "[personal]", "notes": "[personal]"}
    assert updated[1] == {"name": "[personal]", "phone": "[personal]", "credit_days": 0}
    assert updated[2] == {"name": "[personal]", "phone": "[personal]", "credit_days": 10}
    assert str(updated[4]) == pid and updated[3] == ws.user_id
    everything = dump([list(map(str, e)) for e in events(auth_env, ws, "%")])
    for secret in (*PERSONAL, "Secret"):
        assert secret not in everything


MASS_ASSIGNMENT = [
    "id", "tenant_id", "version", "deleted_at", "merged_into_id", "whatsapp_opt_in",
    "opt_in_source", "opt_in_at", "opt_in_phone", "data_source_id", "source_id", "source_hash",
    "name_lower", "missing_since", "created_at", "updated_at", "unknown",
]  # fmt: skip


def test_mass_assignment_is_rejected_on_create_and_patch(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    pid = make_party(auth_env, owner)["id"]
    for key in MASS_ASSIGNMENT:
        value = True if key == "whatsapp_opt_in" else str(uuid.uuid4())
        created = auth_env.request("POST", "/parties", owner, json={"name": "B", key: value})
        assert created.status_code == 422, key
        assert key in created.json()["error"]["message"]
        assert patch(auth_env, owner, pid, {key: value}, 1).status_code == 422, key
    assert scalar(auth_env, "SELECT count(*) FROM parties WHERE tenant_id = :t",
                  t=ws.tenant_id) == 1  # fmt: skip
    current = row(auth_env, pid)
    assert (current["version"], current["whatsapp_opt_in"]) == (1, False)
    assert current["deleted_at"] is None
    # do_not_remind is a platform field: editable by PATCH, not on create
    assert patch(auth_env, owner, pid, {"do_not_remind": True}, 1).status_code == 200
    assert auth_env.request(
        "POST", "/parties", owner, json={"name": "B", "do_not_remind": True}
    ).status_code == 422


@pytest.mark.parametrize(
    "raw",
    [
        b'{"name": "A", "name": "B"}',
        b'{"name": NaN}',
        b'{"name": "A",}',
        b"not json",
        b"",
        b"[]",
        b'"text"',
        b'{"name": "A\\u0000B"}',
        b'{"name": "\xff"}',
    ],
)
def test_hostile_bodies_are_refused_without_echo(auth_env, raw):
    ws, tokens = team(auth_env)
    response = auth_env.request(
        "POST", "/parties", tokens["owner"], content=raw,
        headers={"Content-Type": "application/json"},
    )  # fmt: skip
    assert response.status_code == 422, response.text
    assert set(response.json()) == {"error"}
    assert scalar(auth_env, "SELECT count(*) FROM parties WHERE tenant_id = :t",
                  t=ws.tenant_id) == 0  # fmt: skip


def test_huge_and_odd_values_are_refused(auth_env):
    _, tokens = team(auth_env)
    owner = tokens["owner"]
    for body in (
        {"name": "x" * 5000},
        {"name": "A", "notes": "n" * 2001},
        {"name": "A", "tags": ["t"] * 51},
        {"name": "A", "phone": "9" * 400},
        {"name": "\u202egnp.exe"},
        {"name": "A", "credit_days": 10**12},
    ):
        assert auth_env.request("POST", "/parties", owner, json=body).status_code == 422, body


def test_roles_and_authentication(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    pid = make_party(auth_env, owner, phone=PHONE)["id"]
    other = make_party(auth_env, owner, "Other")["id"]
    writes = [
        ("POST", "/parties", {"name": "N"}),
        ("PATCH", f"/parties/{pid}", {"notes": "x"}),
        ("DELETE", f"/parties/{pid}", None),
        ("POST", f"/parties/{pid}/restore", None),
        ("POST", f"/parties/{pid}/opt-in", {"source": "signed_form", "at": "2026-01-01T00:00:00Z"}),
        ("POST", f"/parties/{pid}/opt-out", None),
        ("POST", "/parties/merge", {"survivor_id": pid, "merge_ids": [other]}),
    ]
    reads = [("GET", "/parties"), ("GET", f"/parties/{pid}"), ("GET", "/parties/duplicates")]
    for method, path, body in writes:
        headers = {"If-Match": '"1"'} if method == "PATCH" else {}
        denied = auth_env.request(method, path, tokens["viewer"], json=body, headers=headers)
        assert denied.status_code == 403, (method, path)
        assert error_code(denied) == "forbidden"
        anonymous = auth_env.request(method, path, json=body, headers=headers)
        assert anonymous.status_code == 401, (method, path)
    for method, path in reads:
        assert auth_env.request(method, path, tokens["viewer"]).status_code == 200
        assert auth_env.request(method, path).status_code == 401
    # staff may write but not merge
    assert auth_env.request(
        "POST", "/parties/merge", tokens["staff"], json={"survivor_id": pid, "merge_ids": [other]}
    ).status_code == 403
    assert patch(auth_env, tokens["staff"], pid, {"notes": "x"}, 1).status_code == 200
    # nothing changed by the refused calls
    assert read(auth_env, owner, other)["deleted_at"] is None


def test_an_api_key_cannot_reach_the_party_endpoints(auth_env):
    ws, tokens = team(auth_env)
    pid = make_party(auth_env, tokens["owner"])["id"]
    key = make_key(auth_env, tokens["owner"], scopes=["api:read", "agent:sync"])["key"]
    for method, path in (
        ("GET", "/parties"), ("GET", f"/parties/{pid}"), ("GET", "/parties/duplicates"),
        ("POST", "/parties"), ("DELETE", f"/parties/{pid}"),
    ):  # fmt: skip
        assert auth_env.request(method, path, key, json={"name": "A"}).status_code == 401


def test_another_tenants_party_is_a_404_on_every_endpoint_and_nothing_changes(auth_env):
    ws_a, tokens_a = team(auth_env)
    ws_b, tokens_b = team(auth_env)
    mine = make_party(auth_env, tokens_a["owner"], "Mine", phone=PHONE)["id"]
    theirs = make_party(auth_env, tokens_b["owner"], "Theirs", phone=PHONE_2)["id"]
    assert grant(auth_env, tokens_b["owner"], theirs).status_code == 200
    snapshot = row(auth_env, theirs)
    owner = tokens_a["owner"]
    attempts = [
        auth_env.request("GET", f"/parties/{theirs}", owner),
        patch(auth_env, owner, theirs, {"notes": "hijack"}, snapshot["version"]),
        auth_env.request("DELETE", f"/parties/{theirs}", owner),
        auth_env.request("POST", f"/parties/{theirs}/restore", owner),
        grant(auth_env, owner, theirs),
        auth_env.request("POST", f"/parties/{theirs}/opt-out", owner),
        merge(auth_env, owner, mine, [theirs]),
        merge(auth_env, owner, theirs, [mine]),
    ]
    for response in attempts:
        assert response.status_code == 404, response.text
        assert error_code(response) == "not_found"
        assert theirs not in response.text
    assert row(auth_env, theirs) == snapshot
    assert read(auth_env, tokens_a["owner"], mine)["version"] == 1
    assert [i["id"] for i in auth_env.request("GET", "/parties", owner).json()["items"]] == [mine]
    assert auth_env.request("GET", "/parties?q=theirs", owner).json()["items"] == []
    # the cursor of another tenant's row is just an invalid cursor
    foreign = auth_env.request(
        "GET", f"/parties?cursor={encode_cursor(uuid.UUID(theirs))}", owner
    )
    assert foreign.status_code == 422


def test_the_version_trigger_bumps_on_every_database_update(auth_env):
    ws, tokens = team(auth_env)
    pid = make_party(auth_env, tokens["owner"])["id"]
    auth_env.owner_sql("UPDATE parties SET notes = 'direct' WHERE id = :i", i=uuid.UUID(pid))
    assert row(auth_env, pid)["version"] == 2
    assert read(auth_env, tokens["owner"], pid)["etag"] == '"2"'
