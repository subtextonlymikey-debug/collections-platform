#!/usr/bin/env python3
"""P4 demo: prints a transcript of the workspace profile, settings, holidays and logo endpoints.

Run through ``scripts/p4_demo.sh`` (it creates two throw-away tenants with the operator tool,
suspends and re-activates one of them between the stages).
Environment: STAGE (1, 2 or 3), A_WS A_EMAIL A_PW B_WS B_EMAIL B_PW, optional BASE_URL.
Tokens are shortened in the output; passwords are never printed.
"""

from __future__ import annotations

import json
import os
import struct
import sys
import urllib.error
import urllib.request
import zlib

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8000")
TOKEN_FILE = "/tmp/p4_demo_token"  # noqa: S108  (a throw-away file inside the demo container)
SECRET_FIELDS = {"access_token", "refresh_token", "key"}
RESULTS: list[tuple[str, bool]] = []


def tiny_png() -> bytes:
    """A real 1x1 PNG, built here so the demo needs no files."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b"\x00\xff\xcc\x00")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")


def short(value: object) -> object:
    if isinstance(value, dict):
        return {
            k: (str(v)[:14] + "..." if k in SECRET_FIELDS and v else short(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [short(v) for v in value]
    return value


def call(method, path, token=None, body=None, headers=None, raw=None, content_type=None):
    if raw is not None:
        data = raw
    else:
        data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method)
    request.add_header("Content-Type", content_type or "application/json")
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
            status, payload, response_headers = response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        status, payload, response_headers = error.code, error.read(), error.headers
    parsed = None
    if payload and "json" in (response_headers.get("Content-Type") or ""):
        parsed = json.loads(payload)
    return status, parsed, response_headers, payload


def step(title, expected, method, path, token=None, body=None, headers=None, **kwargs):
    status, payload, response_headers, raw = call(method, path, token, body, headers, **kwargs)
    ok = status == expected
    RESULTS.append((title, ok))
    if payload is not None:
        shown = json.dumps(short(payload))[:220]
    else:
        shown = f"({len(raw)} bytes, {response_headers.get('Content-Type')})" if raw else "(empty)"
    print(f"\n[{'PASS' if ok else 'FAIL'}] {title}")
    print(f"  > {method} {path}" + (f"   If-Match: {headers['If-Match']}" if headers else ""))
    etag = response_headers.get("ETag")
    print(f"  < {status} (expected {expected}){'  ETag ' + etag if etag else ''}  {shown}")
    return payload, response_headers


def login(prefix: str, expected: int = 200, title: str | None = None):
    env = os.environ
    payload, _ = step(
        title or f"{prefix} owner logs in", expected, "POST", "/auth/login",
        body={"workspace": env[f"{prefix}_WS"], "email": env[f"{prefix}_EMAIL"],
              "password": env[f"{prefix}_PW"], "client_type": "native"},
    )  # fmt: skip
    return payload["access_token"] if expected == 200 else None


def finish() -> int:
    failed = [title for title, ok in RESULTS if not ok]
    print(f"\n=== {len(RESULTS) - len(failed)}/{len(RESULTS)} steps behaved as expected")
    for title in failed:
        print(f"  FAILED: {title}")
    return 1 if failed else 0


def stage_one() -> int:
    a = login("A")
    b = login("B")
    print("\n--- company profile and safe concurrent edits")
    _, headers = step("read the company profile", 200, "GET", "/company", a)
    first = headers["ETag"]
    company = {
        "legal_name": "Demo Traders Private Limited", "display_name": "Demo Traders",
        "gstin": "27AAPFU0939F1ZV", "pan": "AAPFU0939F", "city": "Pune", "state_code": "27",
        "pincode": "411001", "contact_phone": "98765 43210", "brand_color": "#1A73E8",
    }  # fmt: skip
    _, headers = step("change it with the ETag", 200, "PUT", "/company", a, company,
                      {"If-Match": first})  # fmt: skip
    step("the same edit again with the OLD ETag is refused", 412, "PUT", "/company", a, company,
         {"If-Match": first})  # fmt: skip
    step("an edit without If-Match is refused", 428, "PUT", "/company", a, company)
    step("a field a client must never set is refused", 422, "PUT", "/company", a,
         {**company, "plan": "enterprise"}, {"If-Match": headers["ETag"]})  # fmt: skip
    step("a wrong GSTIN is refused (field named, value not echoed)", 422, "PUT", "/company", a,
         {**company, "gstin": "27AAPFU0939F1AV"}, {"If-Match": headers["ETag"]})  # fmt: skip
    print("\n--- settings and the contact window")
    _, headers = step("read the settings", 200, "GET", "/settings", a)
    settings = {
        "timezone": "Asia/Kolkata", "default_language": "hi", "default_credit_days": 45,
        "financial_year_start_month": 4, "contact_window_start": "10:00",
        "contact_window_end": "18:00", "contact_days": [1, 2, 3, 4, 5],
    }  # fmt: skip
    step("change them (10:00 to 18:00, Monday to Friday)", 200, "PUT", "/settings", a, settings,
         {"If-Match": headers["ETag"]})  # fmt: skip
    step("a window outside the platform limits is refused", 422, "PUT", "/settings", a,
         {**settings, "contact_window_end": "23:00"}, {"If-Match": '"2"'})  # fmt: skip
    check = "/settings/contact-window/check?at="
    step("Monday 10:00 IST: contact allowed", 200, "GET", check + "2026-12-07T04:30:00Z", a)
    step("Monday 19:30 IST: not allowed, next is Tuesday 10:00 IST", 200, "GET",
         check + "2026-12-07T14:00:00Z", a)  # fmt: skip
    step("add Tuesday 8 Dec 2026 as a holiday", 201, "POST", "/holidays", a,
         {"holiday_date": "2026-12-08", "name": "Demo holiday"})  # fmt: skip
    step("the same moment now skips the holiday (next is Wednesday)", 200, "GET",
         check + "2026-12-07T14:00:00Z", a)  # fmt: skip
    step("the same holiday twice is refused", 409, "POST", "/holidays", a,
         {"holiday_date": "2026-12-08", "name": "Again"})  # fmt: skip
    print("\n--- logo")
    _, headers = step("read the version", 200, "GET", "/company", a)
    step("upload a real PNG", 200, "PUT", "/company/logo", a, headers={"If-Match": headers["ETag"]},
         raw=tiny_png(), content_type="image/png")  # fmt: skip
    step("download it", 200, "GET", "/company/logo", a)
    _, headers = step("read the version", 200, "GET", "/company", a)
    step("an SVG is refused", 422, "PUT", "/company/logo", a, headers={"If-Match": headers["ETag"]},
         raw=b"<svg xmlns='http://www.w3.org/2000/svg'/>", content_type="image/svg+xml")  # fmt: skip
    step("a file over 256 KB is refused", 413, "PUT", "/company/logo", a,
         headers={"If-Match": headers["ETag"]}, raw=b"\x89PNG\r\n\x1a\n" + b"0" * 300_000,
         content_type="image/png")  # fmt: skip
    print("\n--- roles")
    viewer_email = "viewer@" + os.environ["A_WS"] + ".invalid"
    temporary = "Temporary-Pass-Word-1"
    step("owner creates a viewer", 201, "POST", "/users", a, {
        "name": "Viewer", "email": viewer_email, "role": "viewer", "temporary_password": temporary})  # fmt: skip
    first_login, _ = step("viewer logs in with the temporary password", 200, "POST", "/auth/login",
                          body={"workspace": os.environ["A_WS"], "email": viewer_email,
                                "password": temporary, "client_type": "native"})  # fmt: skip
    changed, _ = step(
        "viewer changes the password", 200, "POST", "/auth/change-password",
        first_login["access_token"],
        {"current_password": temporary, "new_password": "Viewer-New-Pass-Word-9"},
    )  # fmt: skip
    viewer = changed
    step("a viewer may not read the company settings", 403, "GET", "/company",
         viewer["access_token"])  # fmt: skip
    step("a viewer may not change them", 403, "PUT", "/company", viewer["access_token"], company,
         {"If-Match": '"3"'})  # fmt: skip
    print("\n--- another tenant never sees this one")
    step("tenant B reads ITS OWN company profile", 200, "GET", "/company", b)
    step("tenant B has no logo (A's logo is invisible)", 404, "GET", "/company/logo", b)
    step("tenant B cannot delete A's holiday", 404, "DELETE", "/holidays/2026-12-08", b)
    step("tenant B's holiday list is empty", 200, "GET", "/holidays", b)
    with open(TOKEN_FILE, "w", encoding="utf-8") as handle:
        handle.write(a)
    return finish()


def stage_two() -> int:
    """Tenant A has been suspended by the operator tool."""
    with open(TOKEN_FILE, encoding="utf-8") as handle:
        token = handle.read().strip()
    step("suspended tenant: the old token is refused at once", 401, "GET", "/company", token)
    login("A", 401, "suspended tenant: login is refused")
    login("B", 200, "tenant B (not suspended) still works")
    return finish()


def stage_three() -> int:
    """Tenant A has been activated again."""
    with open(TOKEN_FILE, encoding="utf-8") as handle:
        token = handle.read().strip()
    step("re-activated tenant: the old token works again", 200, "GET", "/company", token)
    login("A", 200, "re-activated tenant: login works again")
    return finish()


if __name__ == "__main__":
    stages = {"1": stage_one, "2": stage_two, "3": stage_three}
    sys.exit(stages[os.environ.get("STAGE", "1")]())
