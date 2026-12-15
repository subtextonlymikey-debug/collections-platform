#!/usr/bin/env python3
"""P7 demo: prints a transcript of the party manager, run through ``scripts/p7_demo.sh``.

It runs inside the api container in three stages (the shell script imports files in between).
Environment: STAGE (1, 2 or 3), A_WS A_EMAIL A_PW B_WS B_EMAIL B_PW, optional BASE_URL.
Tokens are shortened in the output; passwords are never printed.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8000")
STATE_FILE = "/tmp/p7_demo_state.json"  # noqa: S108  (a throw-away file inside the demo container)
SECRET_FIELDS = {"access_token", "refresh_token", "key"}
RESULTS: list[tuple[str, bool]] = []
TEMP = "Temporary-Pass-Word-1"


def short(value: object) -> object:
    if isinstance(value, dict):
        return {
            k: (str(v)[:14] + "..." if k in SECRET_FIELDS and v else short(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [short(v) for v in value]
    return value


def call(method, path, token=None, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
            status, payload, response_headers = response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        status, payload, response_headers = error.code, error.read(), error.headers
    parsed = json.loads(payload) if payload else None
    return status, parsed, response_headers


def step(title, expected, method, path, token=None, body=None, headers=None, check=None):
    status, payload, response_headers = call(method, path, token, body, headers)
    ok = status == expected
    note = ""
    if ok and check is not None:
        ok = bool(check(payload, response_headers))
        note = "" if ok else "  (the response did not hold what the step expects)"
    RESULTS.append((title, ok))
    print(f"\n[{'PASS' if ok else 'FAIL'}] {title}")
    print(f"  > {method} {path}" + (f"   If-Match: {headers['If-Match']}" if headers else ""))
    etag = response_headers.get("ETag")
    shown = json.dumps(short(payload))[:230] if payload is not None else "(empty)"
    print(f"  < {status} (expected {expected}){'  ETag ' + etag if etag else ''}  {shown}{note}")
    return payload, response_headers


def login(prefix, who="owner"):
    env = os.environ
    payload, _ = step(
        f"{prefix} {who} logs in", 200, "POST", "/auth/login",
        body={"workspace": env[f"{prefix}_WS"], "email": env[f"{prefix}_EMAIL"],
              "password": env[f"{prefix}_PW"], "client_type": "native"},
    )  # fmt: skip
    return payload["access_token"]


def new_user(owner, role):
    email = f"{role}@{os.environ['A_WS']}.invalid"
    step(f"owner creates a {role}", 201, "POST", "/users", owner,
         {"name": role.title(), "email": email, "role": role,
          "temporary_password": TEMP})  # fmt: skip
    first, _ = step(f"the {role} logs in with the temporary password", 200, "POST", "/auth/login",
                    body={"workspace": os.environ["A_WS"], "email": email, "password": TEMP,
                          "client_type": "native"})  # fmt: skip
    new_password = f"{role.title()}-New-Pass-9"
    changed, _ = step(f"the {role} changes the password", 200, "POST", "/auth/change-password",
                      first["access_token"],
                      {"current_password": TEMP, "new_password": new_password})  # fmt: skip
    return changed["access_token"]


def now_minus(**delta) -> str:
    return (datetime.now(UTC) - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


def save(state):
    with open(STATE_FILE, "w", encoding="utf-8") as handle:
        json.dump(state, handle)


def load():
    with open(STATE_FILE, encoding="utf-8") as handle:
        return json.load(handle)


def db_scalar(sql: str, **params):
    """Read straight from the database as the runtime role, inside tenant A (to prove where a
    row really is; the API has no invoice endpoint before P8)."""
    from sqlalchemy import text

    from app.db import system_session, tenant_session

    with system_session() as session:
        tenant = session.execute(
            text("SELECT id FROM tenants WHERE slug = :s"), {"s": os.environ["A_WS"]}
        ).scalar_one()
    with tenant_session(tenant) as session:
        return session.execute(text(sql), params).scalar_one()


def finish(final: bool = False) -> int:
    results = []
    if os.path.exists(STATE_FILE + ".results"):
        with open(STATE_FILE + ".results", encoding="utf-8") as handle:
            results = [tuple(item) for item in json.load(handle)]
    results += RESULTS
    with open(STATE_FILE + ".results", "w", encoding="utf-8") as handle:
        json.dump(results, handle)
    shown = results if final else RESULTS
    failed = [title for title, ok in shown if not ok]
    print(f"\n=== {len(shown) - len(failed)}/{len(shown)} steps behaved as expected"
          + (" (all stages)" if final else " (this stage)"))
    for title in failed:
        print(f"  FAILED: {title}")
    return 1 if failed else 0


def stage_one() -> int:
    for leftover in (STATE_FILE, STATE_FILE + ".results"):
        if os.path.exists(leftover):
            os.remove(leftover)
    a, b = login("A"), login("B")
    print("\n--- roles")
    staff, viewer = new_user(a, "staff"), new_user(a, "viewer")
    print("\n--- a manual party")
    created, headers = step(
        "staff creates a manual party", 201, "POST", "/parties", staff,
        {"name": "Manual Traders", "phone": "98765 43210", "credit_days": 45,
         "tags": ["Wholesale"]},
        check=lambda p, h: p["party"]["version"] == 1 and p["party"]["phone"] == "+919876543210"
        and p["party"]["can_message"] is False and h["ETag"] == '"1"',
    )  # fmt: skip
    manual = created["party"]["id"]
    step("a viewer can read it", 200, "GET", f"/parties/{manual}", viewer,
         check=lambda p, h: p["party"]["can_message_reason"] == "no_opt_in")  # fmt: skip
    step("consent cannot be set when creating a party", 422, "POST", "/parties", staff,
         {"name": "Forger", "phone": "9876500099", "whatsapp_opt_in": True})  # fmt: skip
    step("a viewer may not create", 403, "POST", "/parties", viewer, {"name": "Nope"})
    save({"a": a, "b": b, "staff": staff, "viewer": viewer, "manual": manual})
    return finish()


def stage_two() -> int:
    state = load()
    a, b, staff, viewer = state["a"], state["b"], state["staff"], state["viewer"]
    manual = state["manual"]

    def find(name):
        status, payload, _headers = call("GET", f"/parties?q={name.replace(' ', '%20')}", a)
        assert status == 200 and payload["items"], f"{name} was not imported"
        return payload["items"][0]

    imported, p3, p4 = find("Imported Traders"), find("Dup Survivor"), find("Dup Twin")
    step("the import created the customers (listed by name prefix)", 200, "GET",
         "/parties?q=imported", a,
         check=lambda p, h: len(p["items"]) == 1
         and p["items"][0]["managed_by_source"] is True)  # fmt: skip
    pid = imported["id"]
    print("\n--- who owns which field")
    step("an imported party: a source-owned field is refused", 409, "PATCH", f"/parties/{pid}",
         a, {"name": "Edited By Hand"}, {"If-Match": f'"{imported["version"]}"'},
         check=lambda p, h: p["error"]["code"] == "managed_by_source")  # fmt: skip
    step("...and nothing changed", 200, "GET", f"/parties/{pid}", a,
         check=lambda p, h: p["party"]["name"] == "Imported Traders"
         and p["party"]["version"] == imported["version"])  # fmt: skip
    step("a platform-owned edit (notes, tags) works on it", 200, "PATCH", f"/parties/{pid}", a,
         {"notes": "pays on the 5th", "tags": ["VIP", "north"]},
         {"If-Match": f'"{imported["version"]}"'})  # fmt: skip
    step("the same kind of edit of a source-owned field works on a MANUAL party", 200, "PATCH",
         f"/parties/{manual}", staff, {"name": "Manual Traders Pvt Ltd"}, {"If-Match": '"1"'},
         check=lambda p, h: p["party"]["name"] == "Manual Traders Pvt Ltd")  # fmt: skip
    print("\n--- consent is evidence")
    step("consent without a source is refused", 422, "POST", f"/parties/{pid}/opt-in", a,
         {"at": now_minus(hours=1)})  # fmt: skip
    step("consent from the future is refused", 422, "POST", f"/parties/{pid}/opt-in", a,
         {"source": "signed_form", "at": "2999-01-01T00:00:00Z"})  # fmt: skip
    step("consent is recorded with source and time: can_message is true", 200, "POST",
         f"/parties/{pid}/opt-in", staff, {"source": "signed_form", "at": now_minus(hours=1)},
         check=lambda p, h: p["party"]["can_message"] is True
         and p["party"]["opt_in_source"] == "signed_form")  # fmt: skip
    step("a manual party: consent for its number", 200, "POST", f"/parties/{manual}/opt-in",
         staff, {"source": "verbal_recorded", "at": now_minus(minutes=30)},
         check=lambda p, h: p["party"]["can_message"] is True)  # fmt: skip
    _, headers = step("read the manual party (ETag)", 200, "GET", f"/parties/{manual}", staff)
    version = headers["ETag"]
    step("the phone is changed: can_message is false (phone_changed)", 200, "PATCH",
         f"/parties/{manual}", staff, {"phone": "9123456780"}, {"If-Match": version},
         check=lambda p, h: p["party"]["can_message"] is False
         and p["party"]["can_message_reason"] == "phone_changed")  # fmt: skip
    step("a stale If-Match is refused", 412, "PATCH", f"/parties/{manual}", staff,
         {"notes": "late"}, {"If-Match": version})  # fmt: skip
    step("a missing If-Match is refused", 428, "PATCH", f"/parties/{manual}", staff,
         {"notes": "late"})  # fmt: skip
    step("consent can be revoked by any writer", 200, "POST", f"/parties/{pid}/opt-out", staff,
         check=lambda p, h: p["party"]["can_message"] is False)  # fmt: skip
    step("and recorded again with new evidence", 200, "POST", f"/parties/{pid}/opt-in", a,
         {"source": "customer_reply", "at": now_minus(minutes=10)},
         check=lambda p, h: p["party"]["can_message"] is True)  # fmt: skip
    print("\n--- roles and isolation")
    step("a viewer may not edit", 403, "PATCH", f"/parties/{pid}", viewer, {"notes": "x"},
         {"If-Match": '"1"'})  # fmt: skip
    step("a viewer may not record consent", 403, "POST", f"/parties/{pid}/opt-in", viewer,
         {"source": "signed_form", "at": now_minus(hours=1)})  # fmt: skip
    step("tenant B cannot read A's party (404)", 404, "GET", f"/parties/{pid}", b)
    step("tenant B cannot change it (404)", 404, "PATCH", f"/parties/{pid}", b,
         {"notes": "hijack"}, {"If-Match": '"1"'})  # fmt: skip
    step("tenant B cannot merge it (404)", 404, "POST", "/parties/merge", b,
         {"survivor_id": pid, "merge_ids": [p3["id"]]})  # fmt: skip
    print("\n--- duplicates and merge")
    step("a duplicate group is found (same phone)", 200, "GET", "/parties/duplicates", viewer,
         check=lambda p, h: any(g["reason"] == "phone"
                                and set(g["party_ids"]) == {p3["id"], p4["id"]}
                                for g in p["groups"]))  # fmt: skip
    step("staff may not merge", 403, "POST", "/parties/merge", staff,
         {"survivor_id": p3["id"], "merge_ids": [p4["id"]]})  # fmt: skip
    step("merging a party with itself is refused", 422, "POST", "/parties/merge", a,
         {"survivor_id": p3["id"], "merge_ids": [p3["id"]]})  # fmt: skip
    step("the owner merges the twin into the survivor (the invoice moves)", 200, "POST",
         "/parties/merge", a, {"survivor_id": p3["id"], "merge_ids": [p4["id"]]},
         check=lambda p, h: p["moved"]["invoices"] == 1
         and p["party"]["can_message"] is False)  # fmt: skip
    step("the merged party is hidden from lists", 200, "GET", "/parties?q=dup", a,
         check=lambda p, h: [i["name"] for i in p["items"]] == ["Dup Survivor"])  # fmt: skip
    save({**state, "imported": pid, "p3": p3["id"], "p4": p4["id"]})
    return finish()


def stage_three() -> int:
    state = load()
    a, staff = state["a"], state["staff"]
    pid, p3, p4, manual = state["imported"], state["p3"], state["p4"], state["manual"]
    print("\n--- an import after the edits")
    step("the import renamed the imported party; our notes and tags survived", 200, "GET",
         f"/parties/{pid}", a,
         check=lambda p, h: p["party"]["name"] == "Imported Traders Renamed"
         and p["party"]["notes"] == "pays on the 5th"
         and p["party"]["tags"] == ["vip", "north"])  # fmt: skip
    step("the import changed the phone: consent no longer counts (phone_changed)", 200, "GET",
         f"/parties/{pid}", a,
         check=lambda p, h: p["party"]["phone"] == "+919000000009"
         and p["party"]["can_message"] is False
         and p["party"]["can_message_reason"] == "phone_changed")  # fmt: skip
    print("\n--- an import after the merge")
    on_survivor = db_scalar("SELECT count(*) FROM invoices WHERE party_id = CAST(:p AS uuid)",
                            p=p3)
    on_merged = db_scalar("SELECT count(*) FROM invoices WHERE party_id = CAST(:p AS uuid)", p=p4)
    ok = (on_survivor, on_merged) == (2, 0)
    title = "both invoices (the moved one and the new one) are on the survivor"
    RESULTS.append((title, ok))
    print(f"\n[{'PASS' if ok else 'FAIL'}] {title}")
    print(f"  < database: survivor has {on_survivor}, merged party has {on_merged}")
    step("the merged party points at the survivor and is deleted", 200, "GET",
         f"/parties/{p4}", a,
         check=lambda p, h: p["party"]["merged_into_id"] == p3
         and p["party"]["deleted_at"] is not None)  # fmt: skip
    step("staff cannot see it at all (404)", 404, "GET", f"/parties/{p4}", staff)
    step("a merged party cannot be restored", 409, "POST", f"/parties/{p4}/restore", a,
         check=lambda p, h: p["error"]["code"] == "merged_party")  # fmt: skip
    print("\n--- delete and restore")
    step("the survivor has open invoices: delete is refused", 409, "DELETE", f"/parties/{p3}",
         a, check=lambda p, h: p["error"]["code"] == "has_open_invoices")  # fmt: skip
    step("a party without invoices can be deleted", 200, "DELETE", f"/parties/{manual}", staff)
    step("it is gone from the list", 200, "GET", "/parties?q=manual", a,
         check=lambda p, h: p["items"] == [])  # fmt: skip
    step("staff may not list deleted parties", 403, "GET", "/parties?include_deleted=true",
         staff)  # fmt: skip
    step("the owner can, and restores it", 200, "POST", f"/parties/{manual}/restore", a,
         check=lambda p, h: p["party"]["deleted_at"] is None)  # fmt: skip
    return finish(final=True)


if __name__ == "__main__":
    stages = {"1": stage_one, "2": stage_two, "3": stage_three}
    sys.exit(stages[os.environ.get("STAGE", "1")]())
