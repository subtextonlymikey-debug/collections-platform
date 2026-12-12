"""The P4 endpoints against a real database: roles, safe concurrent edits, isolation, logo,
holidays, the contact-window check, security events and suspended tenants."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from tests.auth_support import auth_env  # noqa: F401  (pytest fixture)
from tests.db.test_auth_api import create_user, make_key, ready_token
from tests.db.test_auth_safety import logs  # noqa: F401  (pytest fixture)

pytestmark = pytest.mark.db

PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" + b"\x00" * 64
JPEG = b"\xff\xd8\xff" + b"\x00" * 64
FULL = {
    "legal_name": "Acme Traders Private Limited", "display_name": "Acme Traders",
    "gstin": "27AAPFU0939F1ZV", "pan": "AAPFU0939F", "address_line1": "12 Market Road",
    "address_line2": None, "city": "Pune", "state_code": "27", "pincode": "411001",
    "contact_phone": "98765 43210", "contact_email": "accounts@acme.example",
    "brand_color": "#1A73E8",
}  # fmt: skip
MINIMAL = {"legal_name": "Acme Traders Private Limited", "display_name": "Acme Traders"}
SETTINGS = {
    "timezone": "Asia/Kolkata", "default_language": "hi", "default_credit_days": 45,
    "financial_year_start_month": 4, "contact_window_start": "10:00",
    "contact_window_end": "18:00", "contact_days": [1, 2, 3, 4, 5],
}  # fmt: skip
MONDAY_10_IST = "2026-12-07T04:30:00Z"  # 7 Dec 2026 is a Monday


def team(env):
    """A workspace with one user of every role, each with a ready-to-use access token."""
    ws = env.workspace()
    owner = env.token(ws)
    tokens = {"owner": owner}
    for role in ("accountant", "staff", "viewer"):
        _, email, temporary = create_user(env, owner, role)
        tokens[role] = ready_token(env, ws, email, temporary)
    return ws, tokens


def etag(env, token, path):
    response = env.request("GET", path, token)
    assert response.status_code == 200, response.text
    return response.headers["etag"]


def put(env, token, path, body, version, **kwargs):
    return env.request("PUT", path, token, json=body, headers={"If-Match": version}, **kwargs)


def events(env, ws, pattern):
    return env.owner_sql(
        "SELECT action, before, after FROM audit_log WHERE tenant_id = :t AND action LIKE :a "
        "ORDER BY created_at", t=ws.tenant_id, a=pattern,
    )  # fmt: skip


# ----- roles ------------------------------------------------------------------------------


def test_owner_and_accountant_may_read_everyone_else_may_not(auth_env):
    _, tokens = team(auth_env)
    reads = ["/tenant", "/company", "/settings", "/holidays",
             f"/settings/contact-window/check?at={MONDAY_10_IST}"]  # fmt: skip
    for path in reads:
        for role, token in tokens.items():
            expected = 200 if role in {"owner", "accountant"} else 403
            assert auth_env.request("GET", path, token).status_code == expected, (role, path)
        assert auth_env.request("GET", path).status_code == 401, path


def test_only_the_owner_may_change_anything(auth_env):
    _, tokens = team(auth_env)
    version = etag(auth_env, tokens["owner"], "/company")
    changes = [
        ("PUT", "/company", {"json": MINIMAL}),
        ("PUT", "/settings", {"json": SETTINGS}),
        ("PUT", "/company/logo", {"content": PNG, "headers": {"Content-Type": "image/png"}}),
        ("DELETE", "/company/logo", {}),
        ("POST", "/holidays", {"json": {"holiday_date": "2027-01-26", "name": "Republic Day"}}),
        ("DELETE", "/holidays/2027-01-26", {}),
    ]
    for role in ("accountant", "staff", "viewer"):
        for method, path, kwargs in changes:
            kwargs = {**kwargs, "headers": {**kwargs.get("headers", {}), "If-Match": version}}
            response = auth_env.request(method, path, tokens[role], **kwargs)
            assert response.status_code == 403, (role, method, path)
    for method, path, kwargs in changes:
        assert auth_env.request(method, path, **kwargs).status_code == 401, (method, path)
    assert etag(auth_env, tokens["owner"], "/company") == version  # nothing changed


# ----- company profile --------------------------------------------------------------------


def test_company_roundtrip_with_etag_and_a_security_event(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    first = auth_env.request("GET", "/company", owner)
    assert first.headers["etag"] == '"1"'
    assert first.json()["company"]["legal_name"] == f"Company {ws.slug}"
    response = put(auth_env, owner, "/company", FULL, first.headers["etag"])
    assert response.status_code == 200, response.text
    assert response.headers["etag"] == '"2"'
    company = response.json()["company"]
    assert company["contact_phone"] == "+919876543210"  # normalised
    assert company["gstin"] == "27AAPFU0939F1ZV" and company["has_logo"] is False
    assert auth_env.request("GET", "/company", tokens["accountant"]).json()["company"] == company
    [(action, before, after)] = events(auth_env, ws, "company.updated")
    assert action == "company.updated"
    assert after["gstin"] == "27AAPFU0939F1ZV" and before["gstin"] is None
    assert "updated_at" not in after  # only fields that changed, and only real fields


def test_display_name_keeps_the_tenant_name_in_step(auth_env):
    _, tokens = team(auth_env)
    owner = tokens["owner"]
    put(auth_env, owner, "/company", MINIMAL, etag(auth_env, owner, "/company"))
    assert auth_env.request("GET", "/tenant", owner).json()["tenant"]["name"] == "Acme Traders"


def test_a_stale_edit_gets_412_with_the_current_etag_and_changes_nothing(auth_env):
    _, tokens = team(auth_env)
    owner = tokens["owner"]
    old = etag(auth_env, owner, "/company")
    assert put(auth_env, owner, "/company", MINIMAL, old).status_code == 200
    stale = put(auth_env, owner, "/company", {**MINIMAL, "city": "Pune"}, old)
    assert stale.status_code == 412
    assert stale.json()["error"]["code"] == "precondition_failed"
    assert stale.headers["etag"] == '"2"'
    assert auth_env.request("GET", "/company", owner).json()["company"]["city"] is None


@pytest.mark.parametrize("header", ["*", "abc", '"1', '"-1"', '"1" "2"', ""])
def test_a_malformed_if_match_is_refused(auth_env, header):
    _, tokens = team(auth_env)
    response = put(auth_env, tokens["owner"], "/company", MINIMAL, header)
    assert response.status_code == 422, (header, response.text)


def test_a_missing_if_match_gets_428(auth_env):
    _, tokens = team(auth_env)
    for path, body in (("/company", MINIMAL), ("/settings", SETTINGS)):
        response = auth_env.request("PUT", path, tokens["owner"], json=body)
        assert response.status_code == 428, path
        assert response.json()["error"]["code"] == "precondition_required"
    logo = auth_env.request("PUT", "/company/logo", tokens["owner"], content=PNG,
                            headers={"Content-Type": "image/png"})  # fmt: skip
    assert logo.status_code == 428


@pytest.mark.parametrize(
    "field", ["slug", "plan", "status", "id", "tenant_id", "version", "logo", "updated_by"]
)
def test_fields_a_client_must_never_set_are_rejected(auth_env, field):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    before = auth_env.request("GET", "/tenant", owner).json()["tenant"]
    version = etag(auth_env, owner, "/company")
    response = put(auth_env, owner, "/company", {**MINIMAL, field: "x"}, version)
    assert response.status_code == 422, response.text
    assert auth_env.request("GET", "/tenant", owner).json()["tenant"] == before


def test_validation_errors_name_the_field_and_never_echo_the_value(auth_env):
    _, tokens = team(auth_env)
    owner = tokens["owner"]
    version = etag(auth_env, owner, "/company")
    secret = "27AAPFU0939F1AV"  # wrong 14th character
    response = put(auth_env, owner, "/company", {**MINIMAL, "gstin": secret}, version)
    assert response.status_code == 422
    assert "gstin" in response.json()["error"]["message"]
    assert secret not in response.text
    mismatch = put(auth_env, owner, "/company", {**FULL, "state_code": "07"}, version)
    assert mismatch.status_code == 422  # GSTIN says Maharashtra (27), state_code says Delhi


def test_an_unchanged_edit_creates_no_event_and_keeps_the_version(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    first = put(auth_env, owner, "/company", FULL, etag(auth_env, owner, "/company"))
    again = put(auth_env, owner, "/company", FULL, first.headers["etag"])
    assert again.status_code == 200 and again.headers["etag"] == first.headers["etag"]
    assert len(events(auth_env, ws, "company.updated")) == 1


# ----- logo -------------------------------------------------------------------------------


def upload(env, token, data, content_type, version):
    return env.request("PUT", "/company/logo", token, content=data,
                       headers={"Content-Type": content_type, "If-Match": version})  # fmt: skip


@pytest.mark.parametrize(("data", "content_type"), [(PNG, "image/png"), (JPEG, "image/jpeg")])
def test_a_real_png_or_jpeg_is_stored_and_served_safely(auth_env, data, content_type):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    response = upload(auth_env, owner, data, content_type, etag(auth_env, owner, "/company"))
    assert response.status_code == 200, response.text
    assert response.json()["company"]["has_logo"] is True
    for role in ("owner", "accountant"):
        served = auth_env.request("GET", "/company/logo", tokens[role])
        assert served.status_code == 200 and served.content == data
        assert served.headers["content-type"] == content_type
        assert served.headers["x-content-type-options"] == "nosniff"
        assert served.headers["content-disposition"] == "inline"
        assert served.headers["cache-control"] == "no-store"
    [(_, _, after)] = events(auth_env, ws, "company.logo_set")
    assert "logo" not in str(after).replace("logo_content_type", "").replace("logo_size", "")
    assert str(PNG[:8]) not in str(after)  # the bytes are never in an event


@pytest.mark.parametrize(
    ("data", "content_type"),
    [
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "image/svg+xml"),
        (b"<svg/>", "image/png"),                      # SVG claiming to be a PNG
        (b"just some text renamed logo.png", "image/png"),
        (JPEG, "image/png"),                            # real JPEG, wrong declared type
        (PNG, "image/jpeg"),
        (b"GIF89a" + b"\x00" * 20, "image/gif"),
        (b"", "image/png"),
    ],
)
def test_anything_that_is_not_a_real_png_or_jpeg_is_refused(auth_env, data, content_type):
    _, tokens = team(auth_env)
    owner = tokens["owner"]
    response = upload(auth_env, owner, data, content_type, etag(auth_env, owner, "/company"))
    assert response.status_code == 422, response.text
    assert auth_env.request("GET", "/company/logo", owner).status_code == 404


def test_an_oversized_logo_is_refused_with_413(auth_env):
    _, tokens = team(auth_env)
    owner = tokens["owner"]
    big = PNG + b"\x00" * (256 * 1024)
    response = upload(auth_env, owner, big, "image/png", etag(auth_env, owner, "/company"))
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    exact = upload(auth_env, owner, PNG + b"\x00" * (256 * 1024 - len(PNG)), "image/png",
                   etag(auth_env, owner, "/company"))  # fmt: skip
    assert exact.status_code == 200  # exactly 256 KB is allowed


def test_a_logo_upload_with_a_stale_version_gets_412_and_stores_nothing(auth_env):
    _, tokens = team(auth_env)
    owner = tokens["owner"]
    old = etag(auth_env, owner, "/company")
    put(auth_env, owner, "/company", MINIMAL, old)
    assert upload(auth_env, owner, PNG, "image/png", old).status_code == 412
    assert auth_env.request("GET", "/company/logo", owner).status_code == 404


def test_removing_the_logo(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    upload(auth_env, owner, PNG, "image/png", etag(auth_env, owner, "/company"))
    response = auth_env.request("DELETE", "/company/logo", owner)
    assert response.status_code == 200 and response.json()["company"]["has_logo"] is False
    assert auth_env.request("GET", "/company/logo", owner).status_code == 404
    assert len(events(auth_env, ws, "company.logo_removed")) == 1


# ----- settings and the contact window ----------------------------------------------------


def test_settings_roundtrip_and_event(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    default = auth_env.request("GET", "/settings", owner).json()["settings"]
    assert default["timezone"] == "Asia/Kolkata" and default["contact_days"] == [1, 2, 3, 4, 5, 6]
    response = put(auth_env, owner, "/settings", SETTINGS, etag(auth_env, owner, "/settings"))
    assert response.status_code == 200, response.text
    settings = response.json()["settings"]
    assert settings["contact_window_start"] == "10:00"
    assert settings["contact_days"] == [1, 2, 3, 4, 5]
    [(_, before, after)] = events(auth_env, ws, "settings.updated")
    assert before["contact_window_start"] == "09:00" and after["contact_window_start"] == "10:00"


@pytest.mark.parametrize(
    "change",
    [
        {"contact_window_start": "07:00"}, {"contact_window_end": "22:00"},
        {"contact_window_start": "10:00", "contact_window_end": "10:30"},
        {"contact_window_start": "18:00", "contact_window_end": "10:00"},
        {"contact_days": []}, {"contact_days": [0]}, {"contact_days": [8]},
        {"contact_days": "1,2"}, {"timezone": "Mars/Base"}, {"timezone": "../etc/passwd"},
        {"default_language": "fr"}, {"default_credit_days": 366}, {"default_credit_days": -1},
        {"financial_year_start_month": 13}, {"default_credit_days": True},
    ],
)
def test_invalid_settings_are_refused_and_nothing_changes(auth_env, change):
    _, tokens = team(auth_env)
    owner = tokens["owner"]
    version = etag(auth_env, owner, "/settings")
    before = auth_env.request("GET", "/settings", owner).json()
    response = put(auth_env, owner, "/settings", {**SETTINGS, **change}, version)
    assert response.status_code == 422, (change, response.text)
    assert auth_env.request("GET", "/settings", owner).json() == before


def test_every_settings_field_is_required_and_unknown_ones_refused(auth_env):
    _, tokens = team(auth_env)
    owner = tokens["owner"]
    version = etag(auth_env, owner, "/settings")
    for field in SETTINGS:
        body = {k: v for k, v in SETTINGS.items() if k != field}
        assert put(auth_env, owner, "/settings", body, version).status_code == 422, field
    assert put(auth_env, owner, "/settings", {**SETTINGS, "plan": "x"}, version).status_code == 422


def check(env, token, at):
    response = env.request("GET", f"/settings/contact-window/check?at={at}", token)
    assert response.status_code == 200, response.text
    return response.json()


def test_contact_window_check_follows_settings_and_holidays(auth_env):
    _, tokens = team(auth_env)
    owner = tokens["owner"]
    assert check(auth_env, owner, MONDAY_10_IST)["allowed"] is True       # Monday 10:00 IST
    late = check(auth_env, owner, "2026-12-07T14:00:00Z")                  # Monday 19:30 IST
    assert late == {"allowed": False, "next_allowed_utc": "2026-12-08T03:30:00Z"}
    sunday = check(auth_env, owner, "2026-12-13T05:00:00Z")                # Sunday 10:30 IST
    assert sunday == {"allowed": False, "next_allowed_utc": "2026-12-14T03:30:00Z"}
    local = {"holiday_date": "2026-12-08", "name": "Local holiday"}
    added = auth_env.request("POST", "/holidays", owner, json=local)
    assert added.status_code == 201
    skipped = check(auth_env, owner, "2026-12-07T14:00:00Z")               # Tuesday is a holiday
    assert skipped == {"allowed": False, "next_allowed_utc": "2026-12-09T03:30:00Z"}
    assert check(auth_env, owner, "2026-12-08T05:00:00Z")["allowed"] is False
    put(auth_env, owner, "/settings", SETTINGS, etag(auth_env, owner, "/settings"))
    assert check(auth_env, owner, "2026-12-09T03:30:00Z")["allowed"] is False  # 09:00, before 10:00
    assert check(auth_env, owner, "2026-12-09T05:00:00Z")["allowed"] is True


@pytest.mark.parametrize("at", [None, "", "yesterday", "2026-12-07", "2026-12-07T04:30:00",
                                "2026-13-07T04:30:00Z", "2026-12-07 04:30:00Z"])  # fmt: skip
def test_the_check_needs_a_real_moment_with_an_offset(auth_env, at):
    _, tokens = team(auth_env)
    path = "/settings/contact-window/check" + (f"?at={at}" if at is not None else "")
    assert auth_env.request("GET", path, tokens["owner"]).status_code == 422, at


# ----- holidays ---------------------------------------------------------------------------


def test_holidays_add_list_duplicate_and_remove(auth_env):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    many = [{"holiday_date": "2027-01-26", "name": "Republic Day"},
            {"holiday_date": "2027-08-15", "name": "Independence Day"}]  # fmt: skip
    created = auth_env.request("POST", "/holidays", owner, json=many)
    assert created.status_code == 201
    assert [h["holiday_date"] for h in created.json()["holidays"]] == ["2027-01-26", "2027-08-15"]
    duplicate = auth_env.request("POST", "/holidays", owner, json=many[0])
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "holiday_exists"
    twice = auth_env.request("POST", "/holidays", owner, json=[many[1], many[1]])
    assert twice.status_code == 422
    assert auth_env.request("GET", "/holidays", tokens["accountant"]).status_code == 200
    removed = auth_env.request("DELETE", "/holidays/2027-01-26", owner)
    assert removed.status_code == 200
    assert [h["holiday_date"] for h in removed.json()["holidays"]] == ["2027-08-15"]
    assert auth_env.request("DELETE", "/holidays/2027-01-26", owner).status_code == 404
    assert [row[0] for row in events(auth_env, ws, "holiday.%")] == [
        "holiday.added", "holiday.removed"
    ]


def test_at_most_200_holidays_per_tenant(auth_env):
    _, tokens = team(auth_env)
    owner = tokens["owner"]
    start = date(2030, 1, 1)
    batch = [{"holiday_date": (start + timedelta(days=n)).isoformat(), "name": f"H{n}"}
             for n in range(200)]  # fmt: skip
    assert auth_env.request("POST", "/holidays", owner, json=batch).status_code == 201
    extra = {"holiday_date": "2031-06-01", "name": "one too many"}
    over = auth_env.request("POST", "/holidays", owner, json=extra)
    assert over.status_code == 422
    assert len(auth_env.request("GET", "/holidays", owner).json()["holidays"]) == 200
    assert auth_env.request("POST", "/holidays", owner, json=batch * 2).status_code == 422


@pytest.mark.parametrize("body", [
    {"holiday_date": "2027-02-30", "name": "Impossible"},
    {"holiday_date": "27-01-2027", "name": "x"},
    {"holiday_date": "2027-01-26", "name": ""},
    {"holiday_date": "2027-01-26", "name": "x" * 101},
    {"holiday_date": "2027-01-26"},
    {"name": "no date"},
    {"holiday_date": "2027-01-26", "name": "ok", "id": 1},
    [], "text", 7,
])  # fmt: skip
def test_invalid_holidays_are_refused(auth_env, body):
    _, tokens = team(auth_env)
    response = auth_env.request("POST", "/holidays", tokens["owner"], json=body)
    assert response.status_code == 422, (body, response.text)


def test_a_padded_holiday_name_is_trimmed(auth_env):
    _, tokens = team(auth_env)
    body = {"holiday_date": "2027-05-01", "name": "  Labour Day \t"}
    created = auth_env.request("POST", "/holidays", tokens["owner"], json=body)
    assert created.status_code == 201
    assert created.json()["holidays"][0]["name"] == "Labour Day"


def test_deleting_a_malformed_holiday_date_is_refused(auth_env):
    _, tokens = team(auth_env)
    assert auth_env.request("DELETE", "/holidays/not-a-date", tokens["owner"]).status_code == 422


# ----- isolation between tenants ----------------------------------------------------------


def test_one_tenant_never_sees_or_changes_another(auth_env):
    a_ws, a = team(auth_env)
    b_ws, b = team(auth_env)
    b_holiday = {"holiday_date": "2027-03-01", "name": "B only"}
    assert auth_env.request("POST", "/holidays", b["owner"], json=b_holiday).status_code == 201
    put(auth_env, b["owner"], "/company", {**MINIMAL, "legal_name": "B Corp Limited"},
        etag(auth_env, b["owner"], "/company"))  # fmt: skip
    upload(auth_env, b["owner"], PNG, "image/png", etag(auth_env, b["owner"], "/company"))
    assert auth_env.request("GET", "/company", a["owner"]).json()["company"]["legal_name"] == (
        f"Company {a_ws.slug}")  # fmt: skip
    assert auth_env.request("GET", "/holidays", a["owner"]).json()["holidays"] == []
    assert auth_env.request("GET", "/company/logo", a["owner"]).status_code == 404
    assert auth_env.request("DELETE", "/holidays/2027-03-01", a["owner"]).status_code == 404
    assert auth_env.request("GET", "/tenant", a["owner"]).json()["tenant"]["slug"] == a_ws.slug
    still = auth_env.request("GET", "/holidays", b["owner"]).json()["holidays"]
    assert [h["holiday_date"] for h in still] == ["2027-03-01"]
    assert auth_env.request("GET", "/company/logo", b["owner"]).content == PNG
    assert b_ws.slug != a_ws.slug


# ----- suspended tenants ------------------------------------------------------------------


def test_a_suspended_tenant_is_refused_everywhere_and_comes_back_when_activated(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    login = auth_env.login(ws).json()
    key = make_key(auth_env, owner)["key"]
    assert auth_env.request("GET", "/company", owner).status_code == 200
    auth_env.owner_sql("UPDATE tenants SET status = 'suspended' WHERE id = :t", t=ws.tenant_id)
    assert auth_env.request("GET", "/company", owner).status_code == 401
    assert auth_env.request("PUT", "/company", owner, json=MINIMAL,
                            headers={"If-Match": '"1"'}).status_code == 401  # fmt: skip
    assert auth_env.login(ws).status_code == 401
    refreshed = auth_env.request(
        "POST", "/auth/refresh", json={"refresh_token": login["refresh_token"]}
    )
    assert refreshed.status_code == 401
    assert auth_env.request("GET", "/agent/whoami", key).status_code == 401
    auth_env.owner_sql("UPDATE tenants SET status = 'active' WHERE id = :t", t=ws.tenant_id)
    assert auth_env.request("GET", "/company", owner).status_code == 200
    assert auth_env.request("GET", "/agent/whoami", key).status_code == 200
    assert auth_env.login(ws).status_code == 200


# ----- no personal data in the logs --------------------------------------------------------


def test_no_phone_email_or_tax_id_reaches_the_logs(auth_env, logs):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    version = etag(auth_env, owner, "/company")
    assert put(auth_env, owner, "/company", FULL, version).status_code == 200
    put(auth_env, owner, "/company", {**FULL, "gstin": "27AAPFU0939F1AV"}, '"2"')  # refused
    everything = "\n".join(logs.lines)
    for personal in ("9876543210", "98765 43210", "accounts@acme.example", "27AAPFU0939F1ZV",
                     "AAPFU0939F", "27AAPFU0939F1AV", "12 Market Road"):  # fmt: skip
        assert personal not in everything, personal


def test_every_p4_response_is_marked_no_store(auth_env):
    _, tokens = team(auth_env)
    owner = tokens["owner"]
    for path in ("/tenant", "/company", "/settings", "/holidays",
                 f"/settings/contact-window/check?at={MONDAY_10_IST}"):  # fmt: skip
        assert auth_env.request("GET", path, owner).headers["cache-control"] == "no-store", path
