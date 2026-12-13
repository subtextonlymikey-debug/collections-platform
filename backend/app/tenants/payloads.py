"""Turns raw request bodies into validated database values. PURE: no web framework, no database.

* Unknown fields are rejected (no mass assignment). ``slug``, ``plan``, ``status`` and every id
  are never accepted from a client; they are not in any allowed list below.
* PUT replaces the whole resource: required fields must be present, optional ones that are
  missing or blank are cleared.
* The routes (which need P3) call these functions and map ``ValidationFailure`` to the standard
  422 error shape.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import date, datetime

from app.tenants import limits
from app.tenants import validation as v

COMPANY_FIELDS = frozenset({
    "legal_name", "display_name", "gstin", "pan", "address_line1", "address_line2", "city",
    "state_code", "pincode", "contact_phone", "contact_email", "brand_color",
})  # fmt: skip
SETTINGS_FIELDS = frozenset({
    "timezone", "default_language", "default_credit_days", "financial_year_start_month",
    "contact_window_start", "contact_window_end", "contact_days",
})  # fmt: skip
HOLIDAY_FIELDS = frozenset({"holiday_date", "name"})


def _mapping(payload: object, what: str) -> Mapping:
    if not isinstance(payload, Mapping):
        raise v.ValidationFailure(what, "must be a JSON object")
    return payload


def _reject_unknown(payload: Mapping, allowed: frozenset[str]) -> None:
    unknown = sorted(str(key) for key in set(payload) - allowed)
    if unknown:
        raise v.ValidationFailure(unknown[0], "is not an accepted field")


def _required(payload: Mapping, field: str) -> object:
    if field not in payload or payload[field] is None:
        raise v.ValidationFailure(field, "is required")
    return payload[field]


def _optional(function: Callable[[object], object], value: object) -> object:
    """None or a blank string means 'not set'."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return function(value)


def parse_company(payload: object) -> dict[str, object]:
    """Body of PUT /company -> column values."""
    body = _mapping(payload, "company")
    _reject_unknown(body, COMPANY_FIELDS)
    values: dict[str, object] = {
        "legal_name": v.validate_name(_required(body, "legal_name"), "legal_name"),
        "display_name": v.validate_name(_required(body, "display_name"), "display_name"),
        "gstin": v.validate_gstin(body.get("gstin")),
        "pan": v.validate_pan(body.get("pan")),
        "address_line1": v.validate_address_line(
            body.get("address_line1"), "address_line1", required=False
        ),
        "address_line2": v.validate_address_line(
            body.get("address_line2"), "address_line2", required=False
        ),
        "city": _optional(v.validate_city, body.get("city")),
        "state_code": _optional(v.validate_state_code, body.get("state_code")),
        "pincode": _optional(v.validate_pincode, body.get("pincode")),
        "contact_phone": _optional(v.validate_phone, body.get("contact_phone")),
        "contact_email": _optional(v.validate_email, body.get("contact_email")),
        "brand_color": v.validate_brand_color(body.get("brand_color")),
    }
    v.check_gstin_matches_state(values["gstin"], values["state_code"])
    return values


def parse_settings(payload: object) -> dict[str, object]:
    """Body of PUT /settings -> column values (all seven fields are required)."""
    body = _mapping(payload, "settings")
    _reject_unknown(body, SETTINGS_FIELDS)
    start = v.parse_hhmm(_required(body, "contact_window_start"), "contact_window_start")
    end = v.parse_hhmm(_required(body, "contact_window_end"), "contact_window_end")
    v.validate_contact_window(start, end)
    days = v.validate_contact_days(_required(body, "contact_days"))
    return {
        "timezone": v.validate_timezone(_required(body, "timezone")),
        "default_language": v.validate_language(_required(body, "default_language")),
        "default_credit_days": v.validate_credit_days(_required(body, "default_credit_days")),
        "financial_year_start_month": v.validate_financial_year_start_month(
            _required(body, "financial_year_start_month")
        ),
        "contact_window_start": start,
        "contact_window_end": end,
        "contact_days_mask": v.days_to_mask(days),
    }


def parse_holidays(payload: object) -> list[tuple[date, str]]:
    """Body of POST /holidays: one holiday object or a list of them (1 to 200)."""
    items = payload if isinstance(payload, list) else [payload]
    if not 1 <= len(items) <= limits.MAX_HOLIDAYS_PER_TENANT:
        raise v.ValidationFailure(
            "holidays", f"send between 1 and {limits.MAX_HOLIDAYS_PER_TENANT} holidays"
        )
    parsed: list[tuple[date, str]] = []
    seen: set[date] = set()
    for item in items:
        body = _mapping(item, "holiday")
        _reject_unknown(body, HOLIDAY_FIELDS)
        day = v.validate_holiday_date(_required(body, "holiday_date"))
        if day in seen:
            raise v.ValidationFailure("holiday_date", f"{day.isoformat()} is listed twice")
        seen.add(day)
        parsed.append((day, v.validate_holiday_name(_required(body, "name"))))
    return parsed


# --- ETag / If-Match ---

_ETAG_RE = re.compile(r'(?:W/)?"([0-9]{1,9})"')


def format_etag(version: int) -> str:
    return f'"{version}"'


def parse_if_match(header: str | None) -> int | None:
    """None when the header is absent (the route answers 428). Otherwise the version number from
    ``"3"`` (a weak ``W/"3"`` is accepted too). Anything else, including ``*``, is refused."""
    if header is None:
        return None
    match = _ETAG_RE.fullmatch(header.strip())
    if not match:
        raise v.ValidationFailure("If-Match", 'must be the ETag you received, like "3"')
    return int(match.group(1))


# --- the ?at= query of the contact-window check ---

_AT_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?"
    r"(?:Z|[+-][0-9]{2}:[0-9]{2})"
)


def parse_at_utc(value: str | None) -> datetime:
    """A strict ISO 8601 moment WITH a UTC offset (``2026-12-07T03:30:00Z``). A time without an
    offset is refused: the answer would depend on a guess."""
    if value is None or not _AT_RE.fullmatch(value):
        raise v.ValidationFailure("at", "must be a UTC time like 2026-12-07T03:30:00Z")
    try:
        return datetime.fromisoformat(value)
    except ValueError as error:
        raise v.ValidationFailure("at", "is not a real date and time") from error
