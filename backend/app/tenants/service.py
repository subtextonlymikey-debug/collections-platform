"""Database operations behind the P4 endpoints (no web code).

Call every function with a session that is already scoped to ONE tenant (``tenant_session``).
Row level security then hides every other tenant's rows, so a tenant id that is not the caller's
simply finds nothing: ``ResourceNotFound`` (the routes answer 404, never 403).

Each change returns a ``Change`` holding only the fields that changed, with old and new values.
The routes pass it to P3's ``record_event(before=..., after=...)``. Logo BYTES never appear in a
``Change``, only the size and content type.

The routes (which need P3) map: ``ResourceNotFound`` -> 404, ``StaleVersion`` -> 412,
``HolidayExists`` -> 409, ``ValidationFailure`` -> 422.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Tenant, TenantHoliday, TenantProfile, TenantSettings
from app.tenants.contact_window import ContactSettings, contact_allowed
from app.tenants.validation import (
    ValidationFailure,
    check_holiday_capacity,
    mask_to_days,
    validate_logo,
)

COMPANY_COLUMNS = (
    "legal_name", "display_name", "gstin", "pan", "address_line1", "address_line2", "city",
    "state_code", "pincode", "contact_phone", "contact_email", "brand_color",
)  # fmt: skip


class ResourceNotFound(LookupError):
    """Nothing visible to this tenant (it does not exist, or it belongs to someone else)."""


class StaleVersion(Exception):
    def __init__(self, current_version: int) -> None:
        super().__init__("the version sent with If-Match is out of date")
        self.current_version = current_version


class HolidayExists(Exception):
    def __init__(self, day: date) -> None:
        super().__init__(f"a holiday on {day.isoformat()} already exists")
        self.day = day


@dataclass(frozen=True)
class Change:
    """What an edit did. ``before``/``after`` hold the changed fields only (for the event)."""

    changed: bool
    version: int
    before: dict[str, Any] = field(default_factory=dict)
    after: dict[str, Any] = field(default_factory=dict)


def _hhmm(value: time) -> str:
    return f"{value:%H:%M}"


def _diff(old: Mapping[str, Any], new: Mapping[str, Any]) -> tuple[dict, dict]:
    keys = [key for key in new if old.get(key) != new[key]]
    return {key: old.get(key) for key in keys}, {key: new[key] for key in keys}


# --- tenant ---


def get_tenant(session: Session, tenant_id: uuid.UUID) -> dict[str, Any]:
    """Read-only view for GET /tenant: name, slug, status, plan. ``tenants`` has no read
    restriction in the database, so ALWAYS pass the caller's own tenant id (from the token)."""
    row = session.execute(select(Tenant).where(Tenant.id == tenant_id)).scalar_one_or_none()
    if row is None:
        raise ResourceNotFound("tenant")
    return {"name": row.name, "slug": row.slug, "status": row.status, "plan": row.plan}


# --- company profile ---


def _profile(session: Session, tenant_id: uuid.UUID) -> TenantProfile:
    row = session.execute(
        select(TenantProfile).where(TenantProfile.tenant_id == tenant_id)
    ).scalar_one_or_none()
    if row is None:
        raise ResourceNotFound("company")
    return row


def company_view(row: TenantProfile) -> dict[str, Any]:
    view = {column: getattr(row, column) for column in COMPANY_COLUMNS}
    view["logo_content_type"] = row.logo_content_type  # the bytes are never part of the view
    view["has_logo"] = row.logo_content_type is not None
    view["updated_at"] = row.updated_at.isoformat()
    return view


def get_company(session: Session, tenant_id: uuid.UUID) -> tuple[dict[str, Any], int]:
    row = _profile(session, tenant_id)
    return company_view(row), row.version


def _update_profile(
    session: Session,
    tenant_id: uuid.UUID,
    expected_version: int,
    values: Mapping[str, Any],
    user_id: uuid.UUID | None,
) -> None:
    result = session.execute(
        update(TenantProfile)
        .where(TenantProfile.tenant_id == tenant_id, TenantProfile.version == expected_version)
        .values(**values, updated_by=user_id)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 0:  # someone else changed it between our read and write
        current = session.execute(
            select(TenantProfile.version).where(TenantProfile.tenant_id == tenant_id)
        ).scalar_one_or_none()
        raise StaleVersion(current if current is not None else expected_version)


def update_company(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    expected_version: int,
    values: Mapping[str, Any],
    user_id: uuid.UUID | None,
) -> Change:
    """PUT /company. ``values`` comes from ``payloads.parse_company``. The tenant's display name
    (``tenants.name``) is kept equal to ``display_name`` in the same transaction."""
    row = _profile(session, tenant_id)
    if row.version != expected_version:
        raise StaleVersion(row.version)
    before, after = _diff(company_view(row), dict(values))
    if not after:
        return Change(changed=False, version=row.version)
    _update_profile(session, tenant_id, expected_version, values, user_id)
    if "display_name" in after:
        session.execute(
            update(Tenant)
            .where(Tenant.id == tenant_id)
            .values(name=values["display_name"])
            .execution_options(synchronize_session=False)
        )
    session.expire(row)
    return Change(changed=True, version=_profile(session, tenant_id).version,
                  before=before, after=after)  # fmt: skip


# --- logo ---


def _logo_meta(size: int | None, content_type: str | None) -> dict[str, Any] | None:
    return None if content_type is None else {"size": size, "content_type": content_type}


def _current_logo_meta(session: Session, tenant_id: uuid.UUID) -> dict[str, Any] | None:
    size, content_type = session.execute(
        select(func.octet_length(TenantProfile.logo), TenantProfile.logo_content_type).where(
            TenantProfile.tenant_id == tenant_id
        )
    ).one()
    return _logo_meta(size, content_type)


def set_logo(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    data: bytes,
    declared_type: str | None,
    expected_version: int,
    user_id: uuid.UUID | None,
) -> Change:
    """PUT /company/logo. Raises ValidationFailure for anything but a real PNG/JPEG <= 256 KB."""
    content_type = validate_logo(data, declared_type)
    row = _profile(session, tenant_id)
    if row.version != expected_version:
        raise StaleVersion(row.version)
    before = _current_logo_meta(session, tenant_id)
    _update_profile(
        session, tenant_id, expected_version,
        {"logo": bytes(data), "logo_content_type": content_type}, user_id,
    )  # fmt: skip
    session.expire(row)
    return Change(
        changed=True,
        version=_profile(session, tenant_id).version,
        before={"logo": before},
        after={"logo": _logo_meta(len(data), content_type)},
    )


def get_logo(session: Session, tenant_id: uuid.UUID) -> tuple[bytes, str]:
    row = session.execute(
        select(TenantProfile.logo, TenantProfile.logo_content_type).where(
            TenantProfile.tenant_id == tenant_id
        )
    ).one_or_none()
    if row is None or row.logo is None or row.logo_content_type is None:
        raise ResourceNotFound("logo")
    return bytes(row.logo), row.logo_content_type


def delete_logo(session: Session, tenant_id: uuid.UUID, *, user_id: uuid.UUID | None) -> Change:
    row = _profile(session, tenant_id)
    before = _current_logo_meta(session, tenant_id)
    if before is None:
        raise ResourceNotFound("logo")
    _update_profile(
        session, tenant_id, row.version, {"logo": None, "logo_content_type": None}, user_id
    )
    session.expire(row)
    return Change(changed=True, version=_profile(session, tenant_id).version,
                  before={"logo": before}, after={"logo": None})  # fmt: skip


# --- settings ---


def _settings(session: Session, tenant_id: uuid.UUID) -> TenantSettings:
    row = session.execute(
        select(TenantSettings).where(TenantSettings.tenant_id == tenant_id)
    ).scalar_one_or_none()
    if row is None:
        raise ResourceNotFound("settings")
    return row


def settings_view(row: TenantSettings) -> dict[str, Any]:
    return {
        "timezone": row.timezone,
        "default_language": row.default_language,
        "default_credit_days": row.default_credit_days,
        "financial_year_start_month": row.financial_year_start_month,
        "contact_window_start": _hhmm(row.contact_window_start),
        "contact_window_end": _hhmm(row.contact_window_end),
        "contact_days": list(mask_to_days(row.contact_days_mask)),
        "updated_at": row.updated_at.isoformat(),
    }


def get_settings_row(session: Session, tenant_id: uuid.UUID) -> tuple[dict[str, Any], int]:
    row = _settings(session, tenant_id)
    return settings_view(row), row.version


def _values_view(values: Mapping[str, Any]) -> dict[str, Any]:
    """The columns of ``payloads.parse_settings`` in the same shape as ``settings_view``."""
    return {
        "timezone": values["timezone"],
        "default_language": values["default_language"],
        "default_credit_days": values["default_credit_days"],
        "financial_year_start_month": values["financial_year_start_month"],
        "contact_window_start": _hhmm(values["contact_window_start"]),
        "contact_window_end": _hhmm(values["contact_window_end"]),
        "contact_days": list(mask_to_days(values["contact_days_mask"])),
    }


def update_settings(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    expected_version: int,
    values: Mapping[str, Any],
    user_id: uuid.UUID | None,
) -> Change:
    """PUT /settings. ``values`` comes from ``payloads.parse_settings``."""
    row = _settings(session, tenant_id)
    if row.version != expected_version:
        raise StaleVersion(row.version)
    before, after = _diff(settings_view(row), _values_view(values))
    if not after:
        return Change(changed=False, version=row.version)
    result = session.execute(
        update(TenantSettings)
        .where(TenantSettings.tenant_id == tenant_id, TenantSettings.version == expected_version)
        .values(**values, updated_by=user_id)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 0:
        current = _current_settings_version(session, tenant_id)
        raise StaleVersion(current)
    session.expire(row)
    return Change(changed=True, version=_settings(session, tenant_id).version,
                  before=before, after=after)  # fmt: skip


def _current_settings_version(session: Session, tenant_id: uuid.UUID) -> int:
    return session.execute(
        select(TenantSettings.version).where(TenantSettings.tenant_id == tenant_id)
    ).scalar_one()


# --- holidays ---


def list_holidays(session: Session, tenant_id: uuid.UUID) -> list[dict[str, str]]:
    rows = session.execute(
        select(TenantHoliday.holiday_date, TenantHoliday.name)
        .where(TenantHoliday.tenant_id == tenant_id)
        .order_by(TenantHoliday.holiday_date)
    ).all()
    return [{"holiday_date": day.isoformat(), "name": name} for day, name in rows]


def add_holidays(
    session: Session, tenant_id: uuid.UUID, items: Sequence[tuple[date, str]]
) -> Change:
    """POST /holidays. All or nothing. A date that already exists -> HolidayExists (409);
    more than 200 in total -> ValidationFailure (422)."""
    existing = set(
        session.execute(
            select(TenantHoliday.holiday_date).where(TenantHoliday.tenant_id == tenant_id)
        ).scalars()
    )
    for day, _name in items:
        if day in existing:
            raise HolidayExists(day)
    check_holiday_capacity(existing, [day for day, _ in items])
    try:
        session.execute(
            insert(TenantHoliday),
            [{"tenant_id": tenant_id, "holiday_date": d, "name": n} for d, n in items],
        )
        session.flush()
    except IntegrityError as error:  # two requests racing: the database is the final judge
        sqlstate = getattr(error.orig, "sqlstate", None)
        if sqlstate == "23505":
            raise HolidayExists(items[0][0]) from error
        if sqlstate == "23514":
            raise ValidationFailure("holidays", "at most 200 holidays per tenant") from error
        raise
    return Change(
        changed=True,
        version=0,
        after={"added": [{"holiday_date": d.isoformat(), "name": n} for d, n in items]},
    )


def delete_holiday(session: Session, tenant_id: uuid.UUID, day: date) -> Change:
    name = session.execute(
        delete(TenantHoliday)
        .where(TenantHoliday.tenant_id == tenant_id, TenantHoliday.holiday_date == day)
        .returning(TenantHoliday.name)
    ).scalar_one_or_none()
    if name is None:
        raise ResourceNotFound("holiday")
    return Change(changed=True, version=0,
                  before={"holiday_date": day.isoformat(), "name": name})  # fmt: skip


# --- contact window ---


def check_contact_window(
    session: Session, tenant_id: uuid.UUID, at_utc: datetime
) -> tuple[bool, datetime]:
    """GET /settings/contact-window/check: loads this tenant's settings and holidays and calls
    the pure helper."""
    row = _settings(session, tenant_id)
    holidays = set(
        session.execute(
            select(TenantHoliday.holiday_date).where(TenantHoliday.tenant_id == tenant_id)
        ).scalars()
    )
    settings = ContactSettings(
        timezone=row.timezone,
        window_start=row.contact_window_start,
        window_end=row.contact_window_end,
        days=frozenset(mask_to_days(row.contact_days_mask)),
    )
    return contact_allowed(settings, holidays, at_utc)
