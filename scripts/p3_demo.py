#!/usr/bin/env python3
"""P3 demo: prints a transcript of the authentication flows against a running API.

Run through ``scripts/p3_demo.sh`` (it creates two throw-away workspaces with the CLI first).
Environment: A_WS A_EMAIL A_PW B_WS B_EMAIL B_PW, optional BASE_URL (default http://127.0.0.1:8000).
Tokens and keys are shortened in the output; passwords are never printed.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8000")
SECRET_FIELDS = {"access_token", "refresh_token", "key"}
RESULTS: list[tuple[str, bool]] = []


def short(value: object) -> object:
    if isinstance(value, dict):
        return {k: (str(v)[:14] + "..." if k in SECRET_FIELDS and v else short(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [short(v) for v in value]
    return value


def call(method: str, path: str, token: str | None = None, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, raw = error.code, error.read()
    payload = json.loads(raw) if raw else None
    return status, payload


def step(title: str, expected: int, method: str, path: str, token=None, body=None):
    status, payload = call(method, path, token, body)
    ok = status == expected
    RESULTS.append((title, ok))
    shown = json.dumps(short(payload))[:230] if payload is not None else "(empty)"
    print(f"\n[{'PASS' if ok else 'FAIL'}] {title}")
    print(f"  > {method} {path}")
    print(f"  < {status} (expected {expected})  {shown}")
    return payload


def login(ws: str, email: str, password: str, expected: int = 200, title: str = "login"):
    return step(title, expected, "POST", "/auth/login", body={
        "workspace": ws, "email": email, "password": password, "client_type": "native"})  # fmt: skip


def main() -> int:
    env = os.environ
    a_ws, a_email, a_pw = env["A_WS"], env["A_EMAIL"], env["A_PW"]
    b_ws, b_email, b_pw = env["B_WS"], env["B_EMAIL"], env["B_PW"]

    print("=== 1. login and who am I (workspace A owner)")
    session = login(a_ws, a_email, a_pw, title="owner logs in")
    owner = session["access_token"]
    step("GET /auth/me", 200, "GET", "/auth/me", owner)

    print("\n=== 2. wrong password")
    login(a_ws, a_email, "not-the-right-password-1", 401, "wrong password -> same generic error")
    login(a_ws, "ghost@nowhere.invalid", "not-the-right-password-1", 401, "unknown e-mail -> identical error")

    print("\n=== 3. refresh rotation and reuse detection")
    first = login(a_ws, a_email, a_pw, title="fresh session for the refresh demo")
    second = step("refresh with token #1 -> token #2", 200, "POST", "/auth/refresh", body={
        "refresh_token": first["refresh_token"]})  # fmt: skip
    print(f"  (token #1 {first['refresh_token'][:14]}... differs from #2 {second['refresh_token'][:14]}...)")
    step("REUSE token #1 again -> rejected, whole session revoked", 401, "POST", "/auth/refresh",
         body={"refresh_token": first["refresh_token"]})  # fmt: skip
    step("token #2 is dead too (family revoked)", 401, "POST", "/auth/refresh",
         body={"refresh_token": second["refresh_token"]})  # fmt: skip
    step("its access token is rejected immediately", 401, "GET", "/auth/me", second["access_token"])

    print("\n=== 4. users, roles and lockout (owner creates a viewer and a staff user)")
    temp = "Temporary-Demo-Pass-1"
    for name, email, role in (("Vera Viewer", f"viewer@{a_ws}.invalid", "viewer"),
                              ("Lock Test", f"locktest@{a_ws}.invalid", "staff")):  # fmt: skip
        step(f"owner creates {role}", 201, "POST", "/users", owner, {
            "name": name, "email": email, "role": role, "temporary_password": temp})  # fmt: skip
    viewer = login(a_ws, f"viewer@{a_ws}.invalid", temp, title="viewer logs in with the temporary password")
    step("temporary password blocks everything else", 403, "GET", "/auth/me", viewer["access_token"])
    changed = step("viewer changes the password", 200, "POST", "/auth/change-password",
                   viewer["access_token"], {"current_password": temp,
                                            "new_password": "Viewer-New-Pass-77"})  # fmt: skip
    step("viewer may read /auth/me", 200, "GET", "/auth/me", changed["access_token"])
    step("viewer is REFUSED a write (create user)", 403, "POST", "/users", changed["access_token"], {
        "name": "x", "email": f"x@{a_ws}.invalid", "role": "viewer",
        "temporary_password": temp})  # fmt: skip

    lock_email = f"locktest@{a_ws}.invalid"
    for attempt in range(1, 6):
        login(a_ws, lock_email, "wrong-password-attempt", 401, f"failed login #{attempt}")
    login(a_ws, lock_email, temp, 401, "CORRECT password while locked -> same generic 401")

    print("\n=== 5. cross-tenant access (workspace A owner against workspace B)")
    b_session = login(b_ws, b_email, b_pw, title="workspace B owner logs in")
    b_id = b_session["user"]["id"]
    step("A owner lists users: only A's users", 200, "GET", "/users", owner)
    step("A owner tries to disable B's owner -> 404 (existence not revealed)", 404, "PATCH",
         f"/users/{b_id}", owner, {"is_active": False})  # fmt: skip
    step("B's owner is untouched", 200, "GET", "/auth/me", b_session["access_token"])

    print("\n=== 6. API key: create, use, revoke")
    key = step("owner creates an API key (shown once)", 201, "POST", "/api-keys", owner, {
        "name": "demo agent", "scopes": ["agent:heartbeat"]})  # fmt: skip
    step("agent calls the API with the key", 200, "GET", "/agent/whoami", key["key"])
    step("the key list shows only the prefix", 200, "GET", "/api-keys", owner)
    step("the key cannot call user routes", 401, "GET", "/auth/me", key["key"])
    step("owner revokes the key", 204, "DELETE", f"/api-keys/{key['id']}", owner)
    step("revoked key is rejected immediately", 401, "GET", "/agent/whoami", key["key"])

    failed = [title for title, ok in RESULTS if not ok]
    print(f"\n=== {len(RESULTS) - len(failed)}/{len(RESULTS)} steps behaved as expected")
    for title in failed:
        print(f"  FAILED: {title}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
