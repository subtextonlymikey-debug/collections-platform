"""Request-body parsing: unknown fields, required fields, cross-field rules, ETag handling."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest

from app.tenants.payloads import (
    format_etag,
    parse_company,
    parse_holidays,
    parse_at_utc,
    parse_if_match,
    parse_settings,
)
from app.tenants.validation import ValidationFailure, check_gstin_matches_state, days_to_mask

GSTIN = "27AAPFU0939F1ZV"  # a Maharashtra (27) number with a valid checksum
COMPANY = {"legal_name": " Acme Traders Pvt Ltd ", "display_name": "Acme"}
SETTINGS = {
    "timezone": "Asia/Kolkata", "default_language": "en", "default_credit_days": 30,
    "financial_year_start_month": 4, "contact_window_start": "09:00",
    "contact_window_end": "19:00", "contact_days": [1, 2, 3, 4, 5, 6],
}  # fmt: skip


def rejects(function, *args):
    with pytest.raises(ValidationFailure) as error:
        function(*args)
    return error.value


# --- company ---


def test_company_minimal_body_clears_everything_optional():
    values = parse_company(COMPANY)
    assert values["legal_name"] == "Acme Traders Pvt Ltd"
    assert values["display_name"] == "Acme"
    for field in ("gstin", "pan", "address_line1", "address_line2", "city", "state_code",
                  "pincode", "contact_phone", "contact_email", "brand_color"):
        assert values[field] is None, field


def test_company_full_body_is_normalised():
    values = parse_company({
        **COMPANY, "gstin": GSTIN.lower(), "pan": "aapfu0939f", "address_line1": " 12 MG Road ",
        "city": "Pune", "state_code": "27", "pincode": "411001",
        "contact_phone": "98765 43210", "contact_email": "Accounts@Acme.IN",
        "brand_color": "#a1b2c3",
    })  # fmt: skip
    assert values["gstin"] == GSTIN
    assert values["pan"] == "AAPFU0939F"
    assert values["address_line1"] == "12 MG Road"
    assert values["contact_phone"] == "+919876543210"
    assert values["contact_email"] == "accounts@acme.in"
    assert values["brand_color"] == "#A1B2C3"


@pytest.mark.parametrize(
    "field", ["slug", "plan", "status", "id", "tenant_id", "version", "updated_by", "logo",
              "created_at", "is_admin", "unknown"]
)
def test_company_rejects_fields_a_client_must_never_set(field):
    error = rejects(parse_company, {**COMPANY, field: "x"})
    assert error.field == field


@pytest.mark.parametrize("missing", ["legal_name", "display_name"])
def test_company_requires_both_names(missing):
    body = {k: v for k, v in COMPANY.items() if k != missing}
    assert rejects(parse_company, body).field == missing
    rejects(parse_company, {**COMPANY, missing: None})
    rejects(parse_company, {**COMPANY, missing: "   "})


@pytest.mark.parametrize("body", [None, [], "text", 5, [COMPANY]])
def test_company_body_must_be_an_object(body):
    rejects(parse_company, body)


def test_gstin_state_must_agree_when_both_are_set():
    assert parse_company({**COMPANY, "gstin": GSTIN, "state_code": "27"})["state_code"] == "27"
    error = rejects(parse_company, {**COMPANY, "gstin": GSTIN, "state_code": "29"})
    assert error.field == "state_code"
    assert "GSTIN" in error.message


def test_gstin_state_rule_only_applies_when_both_are_present():
    assert parse_company({**COMPANY, "gstin": GSTIN})["state_code"] is None
    assert parse_company({**COMPANY, "state_code": "29"})["gstin"] is None
    check_gstin_matches_state(None, None)
    check_gstin_matches_state(GSTIN, None)
    check_gstin_matches_state(None, "27")
    check_gstin_matches_state(GSTIN, "27")
    rejects(check_gstin_matches_state, GSTIN, "07")


def test_a_gstin_with_a_non_state_prefix_never_matches_an_address_state():
    body = "99AAPFU0939F1Z"
    from app.tenants.validation import gstin_check_character

    gstin = body + gstin_check_character(body)
    assert parse_company({**COMPANY, "gstin": gstin})["gstin"] == gstin
    rejects(parse_company, {**COMPANY, "gstin": gstin, "state_code": "27"})


@pytest.mark.parametrize(
    ("field", "bad"),
    [("gstin", "27AAPFU0939F1ZX"), ("pan", "BAD"), ("pincode", "012345"),
     ("contact_phone", "12345"), ("contact_email", "nope"), ("brand_color", "red"),
     ("state_code", "99"), ("city", "c" * 101), ("address_line1", "a" * 201)],
)
def test_company_field_errors_name_the_field(field, bad):
    assert rejects(parse_company, {**COMPANY, field: bad}).field == field


# --- settings ---


def test_settings_valid_body():
    values = parse_settings({**SETTINGS, "contact_days": [6, 1, 1]})
    assert values["contact_window_start"] == time(9, 0)
    assert values["contact_window_end"] == time(19, 0)
    assert values["contact_days_mask"] == days_to_mask((1, 6))
    assert values["timezone"] == "Asia/Kolkata"


@pytest.mark.parametrize("field", sorted(SETTINGS))
def test_settings_requires_every_field(field):
    body = {k: v for k, v in SETTINGS.items() if k != field}
    assert rejects(parse_settings, body).field == field


@pytest.mark.parametrize("field", ["slug", "plan", "status", "id", "tenant_id", "version"])
def test_settings_rejects_fields_a_client_must_never_set(field):
    assert rejects(parse_settings, {**SETTINGS, field: 1}).field == field


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"contact_window_start": "07:00"}, "contact_window_start"),
        ({"contact_window_end": "21:30"}, "contact_window_end"),
        ({"contact_window_start": "19:00", "contact_window_end": "09:00"}, "contact_window_end"),
        ({"contact_window_start": "09:00", "contact_window_end": "09:30"}, "contact_window"),
        ({"contact_window_start": "9:00"}, "contact_window_start"),
        ({"contact_days": []}, "contact_days"),
        ({"contact_days": [8]}, "contact_days"),
        ({"timezone": "Mars/Phobos"}, "timezone"),
        ({"default_language": "fr"}, "default_language"),
        ({"default_credit_days": 366}, "default_credit_days"),
        ({"default_credit_days": "30"}, "default_credit_days"),
        ({"financial_year_start_month": 13}, "financial_year_start_month"),
    ],
)
def test_settings_invalid_values_name_the_field(change, field):
    assert rejects(parse_settings, {**SETTINGS, **change}).field == field


# --- holidays ---


def test_one_holiday_or_a_list():
    one = parse_holidays({"holiday_date": "2026-10-20", "name": " Diwali "})
    assert one == [(date(2026, 10, 20), "Diwali")]
    many = parse_holidays([
        {"holiday_date": "2026-10-20", "name": "Diwali"},
        {"holiday_date": "2026-10-21", "name": "Padwa"},
    ])  # fmt: skip
    assert [d for d, _ in many] == [date(2026, 10, 20), date(2026, 10, 21)]


@pytest.mark.parametrize(
    "body",
    [
        [], {}, None, "2026-10-20", [None],
        {"holiday_date": "2026-02-30", "name": "x"},
        {"holiday_date": "2026-10-20"},
        {"name": "x"},
        {"holiday_date": "2026-10-20", "name": ""},
        {"holiday_date": "2026-10-20", "name": "x", "id": "1"},
        {"holiday_date": "2026-10-20", "name": "x", "tenant_id": "1"},
        [{"holiday_date": "2026-10-20", "name": "a"}, {"holiday_date": "2026-10-20", "name": "b"}],
    ],
)
def test_holidays_invalid_bodies(body):
    rejects(parse_holidays, body)


def test_holiday_batch_size_limit():
    def batch(n):
        return [{"holiday_date": date.fromordinal(740000 + i).isoformat(), "name": "h"}
                for i in range(n)]  # fmt: skip

    assert len(parse_holidays(batch(200))) == 200
    rejects(parse_holidays, batch(201))


# --- ETag / If-Match ---


@pytest.mark.parametrize("version", [1, 2, 99, 123456789])
def test_etag_round_trip(version):
    assert parse_if_match(format_etag(version)) == version


def test_if_match_missing_is_none_so_the_route_can_answer_428():
    assert parse_if_match(None) is None


@pytest.mark.parametrize("header", ['W/"3"', ' "3" '])
def test_if_match_accepts_weak_and_padded_forms(header):
    assert parse_if_match(header) == 3


@pytest.mark.parametrize(
    "header", ["*", "3", '"abc"', '"3", "4"', '"-1"', '""', "", '"3', '"1234567890"']
)
def test_if_match_malformed_is_refused(header):
    rejects(parse_if_match, header)


# --- ?at= for the contact-window check --------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-12-07T03:30:00Z", datetime(2026, 12, 7, 3, 30, tzinfo=UTC)),
        ("2026-12-07T03:30Z", datetime(2026, 12, 7, 3, 30, tzinfo=UTC)),
        ("2026-12-07T09:00:00+05:30", datetime(2026, 12, 7, 3, 30, tzinfo=UTC)),
        ("2026-12-07T03:30:00.250000Z", datetime(2026, 12, 7, 3, 30, 0, 250000, tzinfo=UTC)),
    ],
)
def test_at_parameter_valid(raw, expected):
    parsed = parse_at_utc(raw)
    assert parsed == expected
    assert parsed.utcoffset() is not None
    assert parsed.astimezone(UTC) - expected == timedelta(0)


@pytest.mark.parametrize(
    "raw",
    [None, "", "2026-12-07", "2026-12-07T03:30:00", "2026-12-07 03:30:00Z", "20261207T033000Z",
     "2026-13-07T03:30:00Z", "2026-02-30T03:30:00Z", "2026-12-07T25:00:00Z", "yesterday",
     "2026-12-07T03:30:00+0530"],
)
def test_at_parameter_invalid(raw):
    assert rejects(parse_at_utc, raw).field == "at"
