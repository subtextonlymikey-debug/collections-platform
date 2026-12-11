"""Strict validators and normalisers for tenant data. Pure functions, no I/O.

Each function returns the NORMALISED value or raises ``ValidationFailure(field, message)``
(a ValueError). The API schemas (P4 endpoints) and the operator tool both call these, so the rules
exist once. Database CHECK constraints repeat the formats as a second line of defence.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterable
from datetime import date, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.tenants import limits


class ValidationFailure(ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


def _fail(field: str, message: str) -> ValidationFailure:
    return ValidationFailure(field, message)


# --- text -------------------------------------------------------------------------------------

# Control characters (Cc) and line/paragraph separators are removed. Format characters (Cf) such
# as the zero-width joiner are KEPT: Hindi and Marathi text needs them.
_STRIPPED_CATEGORIES = {"Cc", "Zl", "Zp"}


def clean_text(value: object, field: str, *, max_length: int, min_length: int = 1) -> str:
    if not isinstance(value, str):
        raise _fail(field, "must be text")
    cleaned = "".join(ch for ch in value if unicodedata.category(ch) not in _STRIPPED_CATEGORIES)
    cleaned = cleaned.strip()
    if len(cleaned) < min_length:
        raise _fail(field, "is required" if min_length else "is too short")
    if len(cleaned) > max_length:
        raise _fail(field, f"must be at most {max_length} characters")
    return cleaned


def optional_text(value: object, field: str, *, max_length: int) -> str | None:
    """None or blank means 'not set'."""
    if value is None:
        return None
    cleaned = clean_text(value, field, max_length=max_length, min_length=0)
    return cleaned or None


def validate_name(value: object, field: str = "name") -> str:
    return clean_text(value, field, max_length=limits.MAX_NAME_LENGTH)


def validate_address_line(value: object, field: str, *, required: bool) -> str | None:
    if required:
        return clean_text(value, field, max_length=limits.MAX_ADDRESS_LINE_LENGTH)
    return optional_text(value, field, max_length=limits.MAX_ADDRESS_LINE_LENGTH)


def validate_city(value: object) -> str:
    return clean_text(value, "city", max_length=limits.MAX_CITY_LENGTH)


# --- identifiers ------------------------------------------------------------------------------

_PAN_RE = re.compile(r"[A-Z]{5}[0-9]{4}[A-Z]")
_GSTIN_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GST_STATE_CODES = frozenset({f"{n:02d}" for n in range(1, 39)} | {"97", "99"})
ADDRESS_STATE_CODES = frozenset(f"{n:02d}" for n in range(1, 39))


def gstin_check_character(first_fourteen: str) -> str:
    """The standard GSTIN check character (a mod-36 Luhn variant) for the first 14 characters."""
    factor, total = 2, 0
    for char in reversed(first_fourteen):
        product = factor * _GSTIN_CHARS.index(char)
        factor = 1 if factor == 2 else 2
        total += product // 36 + product % 36
    return _GSTIN_CHARS[(36 - total % 36) % 36]


def validate_pan(value: object) -> str | None:
    if value is None:
        return None
    text = optional_text(value, "pan", max_length=10)
    if text is None:
        return None
    text = text.upper()
    if not _PAN_RE.fullmatch(text):
        raise _fail("pan", "must look like AAAAA9999A")
    return text


def validate_gstin(value: object) -> str | None:
    if value is None:
        return None
    text = optional_text(value, "gstin", max_length=15)
    if text is None:
        return None
    text = text.upper()
    if len(text) != 15 or any(ch not in _GSTIN_CHARS for ch in text):
        raise _fail("gstin", "must be 15 letters and digits")
    if text[:2] not in GST_STATE_CODES:
        raise _fail("gstin", "starts with an unknown state code")
    if not _PAN_RE.fullmatch(text[2:12]):
        raise _fail("gstin", "characters 3 to 12 must be a valid PAN")
    if text[12] not in "123456789" and not text[12].isalpha():
        raise _fail("gstin", "13th character must be 1 to 9 or a letter")
    if text[13] != "Z":
        raise _fail("gstin", "14th character must be Z")
    if text[14] != gstin_check_character(text[:14]):
        raise _fail("gstin", "check character is wrong")
    return text


# --- contact details --------------------------------------------------------------------------

_PHONE_SEPARATORS = re.compile(r"[ \-().]")
_MOBILE_RE = re.compile(r"[6-9][0-9]{9}")


def validate_phone(value: object) -> str:
    """Indian mobile number -> '+91' + 10 digits. Accepts spaces/dashes and the prefixes
    '+91', '91' (12 digits) and '0' (11 digits)."""
    text = clean_text(value, "contact_phone", max_length=30)
    digits = _PHONE_SEPARATORS.sub("", text)
    if digits.startswith("+91"):
        rest = digits[3:]
    elif digits.startswith("91") and len(digits) == 12:
        rest = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        rest = digits[1:]
    else:
        rest = digits
    if not _MOBILE_RE.fullmatch(rest):
        raise _fail("contact_phone", "must be an Indian mobile number (10 digits, starting 6 to 9)")
    return "+91" + rest


_LOCAL_PART = r"[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_EMAIL_RE = re.compile(rf"{_LOCAL_PART}@{_LABEL}(?:\.{_LABEL})+")


def validate_email(value: object, field: str = "contact_email") -> str:
    text = clean_text(value, field, max_length=limits.MAX_EMAIL_LENGTH).lower()
    local = text.split("@", 1)[0]
    if len(local) > 64 or not _EMAIL_RE.fullmatch(text):
        raise _fail(field, "is not a valid e-mail address")
    return text


_PINCODE_RE = re.compile(r"[1-9][0-9]{5}")


def validate_pincode(value: object) -> str:
    text = clean_text(value, "pincode", max_length=6)
    if not _PINCODE_RE.fullmatch(text):
        raise _fail("pincode", "must be 6 digits and not start with 0")
    return text


def check_gstin_matches_state(gstin: str | None, state_code: str | None) -> None:
    """If both are set, the first two GSTIN digits must equal the address state code.
    (A GSTIN starting 97 or 99 is not tied to a state, so it can never match an address.)"""
    if gstin is not None and state_code is not None and gstin[:2] != state_code:
        raise _fail("state_code", "must equal the first two digits of the GSTIN")


def validate_state_code(value: object) -> str:
    text = clean_text(value, "state_code", max_length=2)
    if text not in ADDRESS_STATE_CODES:
        raise _fail("state_code", "must be a two-digit state code from 01 to 38")
    return text


_COLOR_RE = re.compile(r"#[0-9A-Fa-f]{6}")


def validate_brand_color(value: object) -> str | None:
    if value is None:
        return None
    text = optional_text(value, "brand_color", max_length=7)
    if text is None:
        return None
    if not _COLOR_RE.fullmatch(text):
        raise _fail("brand_color", "must look like #RRGGBB")
    return text.upper()


# --- settings ---------------------------------------------------------------------------------

_TZ_NAME_RE = re.compile(r"[A-Za-z0-9_+\-/]+")


def validate_timezone(value: object) -> str:
    """Must exist in the system time zone database (blocks path tricks like '../x')."""
    name = clean_text(value, "timezone", max_length=64)
    if not _TZ_NAME_RE.fullmatch(name):
        raise _fail("timezone", "is not a valid IANA time zone name")
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as error:
        raise _fail("timezone", "is not a known IANA time zone") from error
    return name


def validate_language(value: object) -> str:
    if value not in limits.LANGUAGES:
        raise _fail("default_language", f"must be one of {', '.join(limits.LANGUAGES)}")
    return value


def _validate_int(value: object, field: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _fail(field, "must be a whole number")
    if not low <= value <= high:
        raise _fail(field, f"must be between {low} and {high}")
    return value


def validate_credit_days(value: object) -> int:
    return _validate_int(value, "default_credit_days", 0, limits.MAX_CREDIT_DAYS)


def validate_financial_year_start_month(value: object) -> int:
    return _validate_int(value, "financial_year_start_month", 1, 12)


_HHMM_RE = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")


def parse_hhmm(value: object, field: str) -> time:
    """Strict 'HH:MM' (24 hour) -> time."""
    if not isinstance(value, str) or not (match := _HHMM_RE.fullmatch(value)):
        raise _fail(field, "must be a time like 09:00")
    return time(int(match.group(1)), int(match.group(2)))


def validate_contact_window(start: time, end: time) -> tuple[time, time]:
    """Start before end, both inside the platform limits, at least 1 hour, single day."""
    if not isinstance(start, time) or not isinstance(end, time):
        raise _fail("contact_window", "start and end must be times")
    if start >= end:
        raise _fail("contact_window_end", "must be after the start (no overnight windows)")
    if start < limits.CONTACT_WINDOW_EARLIEST:
        earliest = f"{limits.CONTACT_WINDOW_EARLIEST:%H:%M}"
        raise _fail("contact_window_start", f"may not be before {earliest}")
    if end > limits.CONTACT_WINDOW_LATEST:
        latest = f"{limits.CONTACT_WINDOW_LATEST:%H:%M}"
        raise _fail("contact_window_end", f"may not be after {latest}")
    length = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    if length * 60 < limits.CONTACT_WINDOW_MIN_LENGTH.total_seconds():
        raise _fail("contact_window", "must be at least 1 hour long")
    return start, end


def validate_contact_days(values: object) -> tuple[int, ...]:
    """ISO weekdays (Monday=1 ... Sunday=7). At least one, so contact is never impossible."""
    if isinstance(values, (str, bytes)) or not isinstance(values, Iterable):
        raise _fail("contact_days", "must be a list of weekday numbers 1 to 7")
    days = set()
    for item in values:
        days.add(_validate_int(item, "contact_days", 1, 7))
    if not days:
        raise _fail("contact_days", "must contain at least one day")
    return tuple(sorted(days))


def days_to_mask(days: Iterable[int]) -> int:
    """Stored as a 7-bit number (Monday = bit 0): non-empty is enforced by the database."""
    mask = 0
    for day in days:
        mask |= 1 << (day - 1)
    return mask


def mask_to_days(mask: int) -> tuple[int, ...]:
    return tuple(day for day in range(1, 8) if mask & (1 << (day - 1)))


# --- holidays ---------------------------------------------------------------------------------

_ISO_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def validate_holiday_date(value: object) -> date:
    """A real calendar date, given as a date or strictly as 'YYYY-MM-DD'."""
    if isinstance(value, date) and not hasattr(value, "hour"):  # datetime is not a date here
        return value
    if isinstance(value, str) and _ISO_DATE_RE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise _fail("holiday_date", "must be a real date like 2026-10-20")


def validate_holiday_name(value: object) -> str:
    return clean_text(value, "name", max_length=limits.MAX_HOLIDAY_NAME_LENGTH)


def check_holiday_capacity(existing: Collection[date], adding: Collection[date]) -> None:
    """At most 200 distinct holidays per tenant (after the add)."""
    if len(set(existing) | set(adding)) > limits.MAX_HOLIDAYS_PER_TENANT:
        raise _fail("holidays", f"at most {limits.MAX_HOLIDAYS_PER_TENANT} holidays per tenant")


# --- logo -------------------------------------------------------------------------------------

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_JPEG_SIGNATURE = b"\xff\xd8\xff"
LOGO_TYPES = {"image/png", "image/jpeg"}


def sniff_logo_type(data: bytes) -> str | None:
    """The REAL type from the file's first bytes (never from its name or declared type)."""
    if data.startswith(_PNG_SIGNATURE) and data[12:16] == b"IHDR":
        return "image/png"
    if data.startswith(_JPEG_SIGNATURE):
        return "image/jpeg"
    return None


def validate_logo(data: object, declared_type: str | None) -> str:
    """Returns the content type to store. PNG or JPEG only, 1 byte to 256 KB, and the declared
    type must agree with the real signature. SVG and everything else is rejected."""
    if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
        raise _fail("logo", "is empty")
    if len(data) > limits.MAX_LOGO_BYTES:
        raise _fail("logo", f"must be at most {limits.MAX_LOGO_BYTES // 1024} KB")
    detected = sniff_logo_type(bytes(data))
    if detected is None:
        raise _fail("logo", "must be a PNG or JPEG image")
    if declared_type is not None and declared_type.split(";")[0].strip().lower() != detected:
        raise _fail("logo", "the declared type does not match the file contents")
    return detected


# --- operator tool ----------------------------------------------------------------------------

_SLUG_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")


def validate_slug(value: object) -> str:
    """3 to 40 characters, lower-case letters, digits and hyphens, no leading/trailing hyphen,
    not reserved. The slug is immutable once a tenant exists (it is used to log in)."""
    if not isinstance(value, str):
        raise _fail("slug", "must be text")
    if not limits.SLUG_MIN_LENGTH <= len(value) <= limits.SLUG_MAX_LENGTH:
        low, high = limits.SLUG_MIN_LENGTH, limits.SLUG_MAX_LENGTH
        raise _fail("slug", f"must be {low} to {high} characters")
    if not _SLUG_RE.fullmatch(value):
        raise _fail("slug", "may use only lower-case letters, digits and hyphens, and may not "
                            "start or end with a hyphen")
    if value in limits.RESERVED_SLUGS:
        raise _fail("slug", "is reserved")
    return value
