"""One parametrized test per field: valid, invalid and boundary values."""

from __future__ import annotations

from datetime import date, time

import pytest

from app.tenants import limits
from app.tenants.validation import (
    ValidationFailure,
    check_holiday_capacity,
    clean_text,
    days_to_mask,
    gstin_check_character,
    mask_to_days,
    parse_hhmm,
    sniff_logo_type,
    validate_address_line,
    validate_brand_color,
    validate_city,
    validate_contact_days,
    validate_contact_window,
    validate_credit_days,
    validate_email,
    validate_financial_year_start_month,
    validate_gstin,
    validate_holiday_date,
    validate_holiday_name,
    validate_language,
    validate_logo,
    validate_name,
    validate_pan,
    validate_phone,
    validate_pincode,
    validate_slug,
    validate_state_code,
    validate_timezone,
)

PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 20
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 20


def rejects(function, *args, **kwargs):
    with pytest.raises(ValidationFailure):
        function(*args, **kwargs)


# --- text ---


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Acme Traders  ", "Acme Traders"),
        ("Acme\x00 Tra\x07ders\n", "Acme Traders"),          # control characters stripped
        ("Acme\u2028Traders", "AcmeTraders"),                 # line separator stripped
        ("\tAcme\t", "Acme"),
        ("श्री गणेश ट्रेडर्स", "श्री गणेश ट्रेडर्स"),  # Devanagari kept
        ("क\u200dष", "क\u200dष"),  # zero-width joiner kept
        ("a" * 200, "a" * 200),                               # boundary: exactly 200
    ],
)
def test_name_accepts_and_cleans(raw, expected):
    assert validate_name(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "\x00\x01", "a" * 201, None, 5, b"abc", ["a"]])
def test_name_rejects(raw):
    rejects(validate_name, raw)


def test_clean_text_limits_are_per_call():
    assert clean_text("a" * 100, "city", max_length=100) == "a" * 100
    rejects(clean_text, "a" * 101, "city", max_length=100)
    assert validate_city("Pune") == "Pune"
    rejects(validate_city, "c" * (limits.MAX_CITY_LENGTH + 1))


def test_address_line_required_and_optional():
    assert validate_address_line("12 MG Road", "address_line1", required=True) == "12 MG Road"
    rejects(validate_address_line, "", "address_line1", required=True)
    assert validate_address_line("", "address_line2", required=False) is None
    assert validate_address_line(None, "address_line2", required=False) is None
    assert validate_address_line("  Floor 2 ", "address_line2", required=False) == "Floor 2"
    rejects(validate_address_line, "x" * 201, "address_line2", required=False)


# --- GSTIN / PAN ---

REAL_GSTINS = ["27AAPFU0939F1ZV", "27AAACR5055K1Z7", "07AAGFF2194N1Z1", "09AAACH7409R1ZZ"]


@pytest.mark.parametrize("gstin", REAL_GSTINS)
def test_gstin_real_numbers_pass_the_checksum(gstin):
    assert validate_gstin(gstin) == gstin


def test_gstin_lowercase_and_spaces_are_normalised():
    assert validate_gstin(" 27aapfu0939f1zv ") == "27AAPFU0939F1ZV"


@pytest.mark.parametrize(
    "gstin",
    [
        "27AAPFU0939F1ZX",    # wrong check character
        "27AAPFU0939F1Z0",    # wrong check character
        "27AAPFU0939F2ZV",    # one character changed: checksum no longer matches
        "27AAPFU0939F1AV",    # 14th must be Z
        "00AAPFU0939F1ZV",    # state code 00
        "39AAPFU0939F1ZV",    # state code 39
        "27AAPF10939F1ZV",    # PAN part wrong (digit where letter belongs)
        "27AAPFU0939F0ZV",    # 13th character 0 is not allowed
        "27AAPFU0939F1Z",     # 14 characters
        "27AAPFU0939F1ZVV",   # 16 characters
        "27AAPFU0939F1Z-",    # symbol
    ],
)
def test_gstin_wrong_numbers_are_rejected(gstin):
    rejects(validate_gstin, gstin)


def test_gstin_state_codes_97_and_99_are_allowed_when_the_checksum_matches():
    body = "97AAPFU0939F1Z"
    assert validate_gstin(body + gstin_check_character(body)) == body + gstin_check_character(body)
    body = "99AAPFU0939F1Z"
    assert validate_gstin(body + gstin_check_character(body)) == body + gstin_check_character(body)


@pytest.mark.parametrize("empty", [None, "", "   "])
def test_gstin_and_pan_are_optional(empty):
    assert validate_gstin(empty) is None
    assert validate_pan(empty) is None


@pytest.mark.parametrize("pan", ["AAPFU0939F", "abcde1234f"])
def test_pan_valid(pan):
    assert validate_pan(pan) == pan.upper()


@pytest.mark.parametrize(
    "pan", ["AAPFU0939", "AAPFU09390", "1APFU0939F", "AAPFU093FF", "AAPF-0939F", "AAPFU0939FF"]
)
def test_pan_invalid(pan):
    rejects(validate_pan, pan)


# --- phone / e-mail ---


@pytest.mark.parametrize(
    "raw",
    ["9876543210", "+919876543210", "+91 98765 43210", "919876543210", "09876543210",
     "(98765) 43-210", "98765.43210"],
)
def test_phone_is_normalised(raw):
    assert validate_phone(raw) == "+919876543210"


@pytest.mark.parametrize("first", ["6", "7", "8", "9"])
def test_phone_first_digit_boundary_valid(first):
    assert validate_phone(f"{first}123456789") == f"+91{first}123456789"


@pytest.mark.parametrize(
    "raw",
    ["5876543210", "0876543210", "987654321", "98765432101", "+449876543210", "+91987654321",
     "abcdefghij", "+91+9876543210", "", "   "],
)
def test_phone_rejected(raw):
    rejects(validate_phone, raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Accounts@Acme.IN", "accounts@acme.in"),
        ("  a.b+tag@sub.example.co.in ", "a.b+tag@sub.example.co.in"),
        ("x@y.zz", "x@y.zz"),
    ],
)
def test_email_valid_and_lowercased(raw, expected):
    assert validate_email(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["no-at-sign", "a@b", "@b.com", "a@.com", "a@b..com", ".a@b.com", "a..b@c.com", "a b@c.com",
     "a@b.c om", "a@-b.com", "a" * 65 + "@b.com", "", "a@" + "b" * 250 + ".com"],
)
def test_email_rejected(raw):
    rejects(validate_email, raw)


def test_email_length_boundary_254():
    local, domain = "a" * 64, ("b" * 60 + ".") * 3
    address = f"{local}@{domain}com"
    assert len(address) <= 254
    assert validate_email(address) == address
    rejects(validate_email, f"{local}@{('b' * 60 + '.') * 4}com")  # > 254


# --- address / colour ---


@pytest.mark.parametrize("raw", ["411001", "110001", "999999", "100000"])
def test_pincode_valid(raw):
    assert validate_pincode(raw) == raw


@pytest.mark.parametrize(
    "raw", ["011001", "41100", "4110011", "41100a", "\uff14\uff11\uff11\uff10\uff10\uff11", "", " "]
)
def test_pincode_invalid(raw):
    rejects(validate_pincode, raw)


@pytest.mark.parametrize("raw", ["01", "27", "38", "09"])
def test_state_code_valid(raw):
    assert validate_state_code(raw) == raw


@pytest.mark.parametrize("raw", ["00", "39", "1", "027", "MH", "99", ""])
def test_state_code_invalid(raw):
    rejects(validate_state_code, raw)


@pytest.mark.parametrize(
    ("raw", "expected"), [("#a1b2c3", "#A1B2C3"), ("#FFFFFF", "#FFFFFF"), ("#000000", "#000000")]
)
def test_brand_colour_valid(raw, expected):
    assert validate_brand_color(raw) == expected


@pytest.mark.parametrize("raw", ["a1b2c3", "#abc", "#a1b2c3d", "#gggggg", "red", "rgb(1,2,3)"])
def test_brand_colour_invalid(raw):
    rejects(validate_brand_color, raw)


def test_brand_colour_optional():
    assert validate_brand_color(None) is None
    assert validate_brand_color("") is None


# --- settings ---


@pytest.mark.parametrize("name", ["Asia/Kolkata", "America/New_York", "Europe/London", "UTC"])
def test_timezone_valid(name):
    assert validate_timezone(name) == name


@pytest.mark.parametrize(
    "name", ["Mars/Phobos", "Asia/Calcutta2", "../etc/passwd", "Asia/Kolkata/../UTC", "", "IST ",
             "asia kolkata", "Asia\\Kolkata", "A" * 65]
)
def test_timezone_invalid(name):
    # "IST " is cleaned to "IST", which is not an IANA zone name.
    rejects(validate_timezone, name)


@pytest.mark.parametrize("language", ["en", "hi", "mr"])
def test_language_valid(language):
    assert validate_language(language) == language


@pytest.mark.parametrize("language", ["fr", "EN", "english", "", None, 1])
def test_language_invalid(language):
    rejects(validate_language, language)


@pytest.mark.parametrize("days", [0, 1, 30, 364, 365])
def test_credit_days_valid_including_boundaries(days):
    assert validate_credit_days(days) == days


@pytest.mark.parametrize("days", [-1, 366, 30.5, "30", None, True, False])
def test_credit_days_invalid(days):
    rejects(validate_credit_days, days)


@pytest.mark.parametrize("month", list(range(1, 13)))
def test_financial_year_start_month_valid(month):
    assert validate_financial_year_start_month(month) == month


@pytest.mark.parametrize("month", [0, 13, -1, 4.0, "4", None, True])
def test_financial_year_start_month_invalid(month):
    rejects(validate_financial_year_start_month, month)


# --- contact window ---


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (time(9, 0), time(19, 0)),      # default
        (time(8, 0), time(21, 0)),      # exactly the platform limits
        (time(8, 0), time(9, 0)),       # exactly one hour
        (time(20, 0), time(21, 0)),
        (time(12, 30), time(13, 30)),
    ],
)
def test_contact_window_valid(start, end):
    assert validate_contact_window(start, end) == (start, end)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (time(19, 0), time(9, 0)),      # overnight
        (time(9, 0), time(9, 0)),       # empty
        (time(7, 59), time(12, 0)),     # starts before 08:00
        (time(12, 0), time(21, 1)),     # ends after 21:00
        (time(9, 0), time(9, 59)),      # shorter than one hour
        (time(22, 0), time(23, 0)),
        (time(0, 0), time(23, 59)),
    ],
)
def test_contact_window_invalid(start, end):
    rejects(validate_contact_window, start, end)


@pytest.mark.parametrize("raw", ["00:00", "09:00", "19:30", "23:59"])
def test_parse_hhmm_valid(raw):
    assert parse_hhmm(raw, "start").strftime("%H:%M") == raw


@pytest.mark.parametrize("raw", ["9:00", "24:00", "09:60", "09:00:00", "0900", "", None, 900])
def test_parse_hhmm_invalid(raw):
    rejects(parse_hhmm, raw, "start")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [([1, 2, 3, 4, 5, 6], (1, 2, 3, 4, 5, 6)), ([7], (7,)), ([3, 1, 3], (1, 3)), ((1, 7), (1, 7))],
)
def test_contact_days_valid(raw, expected):
    assert validate_contact_days(raw) == expected


@pytest.mark.parametrize("raw", [[], [0], [8], [1.5], ["1"], [True], "123", None, 5, [1, None]])
def test_contact_days_invalid(raw):
    rejects(validate_contact_days, raw)


def test_days_mask_round_trip_for_every_subset():
    for mask in range(1, 128):
        assert days_to_mask(mask_to_days(mask)) == mask
    assert days_to_mask((1, 2, 3, 4, 5, 6)) == 0b0111111
    assert mask_to_days(0b1000000) == (7,)


# --- holidays ---


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("2026-10-20", date(2026, 10, 20)), ("2028-02-29", date(2028, 2, 29)),
     (date(2026, 1, 26), date(2026, 1, 26))],
)
def test_holiday_date_valid(raw, expected):
    assert validate_holiday_date(raw) == expected


@pytest.mark.parametrize(
    "raw", ["2026-02-30", "2027-02-29", "2026-13-01", "20261020", "2026-1-5", "20 Oct 2026", "",
            None, 20261020, "2026-W43-2"]
)
def test_holiday_date_invalid(raw):
    rejects(validate_holiday_date, raw)


@pytest.mark.parametrize("name", ["Diwali", "a", "x" * 100, "  Gudi Padwa  "])
def test_holiday_name_valid(name):
    assert validate_holiday_name(name) == name.strip()


@pytest.mark.parametrize("name", ["", "   ", "x" * 101, None])
def test_holiday_name_invalid(name):
    rejects(validate_holiday_name, name)


def test_holiday_capacity_is_200_distinct_dates():
    start = date(2026, 1, 1)
    existing = [date.fromordinal(start.toordinal() + i) for i in range(199)]
    check_holiday_capacity(existing, [date.fromordinal(start.toordinal() + 199)])  # 200: fine
    rejects(check_holiday_capacity, existing, [date(2030, 1, 1), date(2030, 1, 2)])  # 201
    check_holiday_capacity(existing, existing[:5])  # re-adding existing dates adds nothing


# --- logo ---


def test_logo_real_png_and_jpeg_accepted():
    assert validate_logo(PNG, "image/png") == "image/png"
    assert validate_logo(JPEG, "image/jpeg") == "image/jpeg"
    assert validate_logo(PNG, None) == "image/png"
    assert validate_logo(PNG, "IMAGE/PNG; charset=binary") == "image/png"


@pytest.mark.parametrize(
    ("data", "declared"),
    [
        (b'<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>', "image/svg+xml"),
        (b'<svg xmlns="http://www.w3.org/2000/svg"/>', "image/png"),   # SVG pretending
        (b"just some text renamed logo.png", "image/png"),
        (PNG, "image/jpeg"),                                            # wrong declared type
        (JPEG, "image/png"),
        (PNG, "image/gif"),
        (b"GIF89a" + b"\x00" * 20, "image/gif"),
        (b"%PDF-1.7", "application/pdf"),
        (b"\x89PNG\r\n\x1a\n" + b"junk", "image/png"),                 # signature but no IHDR
        (b"", "image/png"),                                             # empty
        (PNG + b"\x00" * limits.MAX_LOGO_BYTES, "image/png"),           # over 256 KB
        ("not bytes", "image/png"),
        (None, "image/png"),
    ],
)
def test_logo_bad_uploads_rejected(data, declared):
    rejects(validate_logo, data, declared)


@pytest.mark.parametrize(
    "data", [b'<svg xmlns="http://www.w3.org/2000/svg"/>', b"plain text", b"GIF89a", b"\x00" * 64]
)
def test_logo_is_judged_by_its_bytes_even_when_no_type_is_declared(data):
    rejects(validate_logo, data, None)


def test_logo_size_boundary_is_exactly_256_kb():
    at_limit = PNG + b"\x00" * (limits.MAX_LOGO_BYTES - len(PNG))
    assert len(at_limit) == limits.MAX_LOGO_BYTES
    assert validate_logo(at_limit, "image/png") == "image/png"
    rejects(validate_logo, at_limit + b"\x00", "image/png")


def test_sniff_ignores_everything_but_the_first_bytes():
    assert sniff_logo_type(PNG) == "image/png"
    assert sniff_logo_type(JPEG) == "image/jpeg"
    assert sniff_logo_type(b"<svg/>") is None
    assert sniff_logo_type(b"") is None


# --- slug (operator tool) ---


@pytest.mark.parametrize("slug", ["acme", "abc", "a-b", "acme-traders-2", "a" * 40, "9lives"])
def test_slug_valid(slug):
    assert validate_slug(slug) == slug


@pytest.mark.parametrize(
    "slug",
    ["ab", "a" * 41, "-acme", "acme-", "Acme", "ac me", "acme_traders", "acme.in", "\u0905\u0915",
     "", "admin", "api", "www", "app", None, 5],
)
def test_slug_invalid_or_reserved(slug):
    rejects(validate_slug, slug)
