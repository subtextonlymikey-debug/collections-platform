"""May we contact this tenant's customers right now? A PURE function: no database, no web code,
no clock inside (the caller passes the moment), so it is trivial to test and safe to call from
anywhere.

    contact_allowed(settings, holidays, at_utc) -> (allowed, next_allowed_utc)

Rules (all evaluated in the tenant's own time zone):

* the local weekday must be one of ``settings.days`` (ISO: Monday=1 ... Sunday=7);
* the local date must not be in ``holidays``;
* the local time must be inside the window: ``start <= time < end``. The START is inclusive and
  the END is exclusive: at exactly 09:00 contact is allowed, at exactly 19:00 it is not.

``next_allowed_utc`` is ``at_utc`` itself when contact is allowed now; otherwise the next
moment that is allowed, which is always the START of an allowed local day (today if the window has
not opened yet, otherwise a later day, possibly several days away or after consecutive holidays).

Daylight saving: the target is built as local wall-clock time (start of the window on that date)
and then converted to UTC, so 09:00 stays 09:00 local across a clock change. A window start that
falls in a skipped hour uses the offset from before the change; the platform limits (window
between 08:00 and 21:00) keep real windows clear of such gaps.

It never loops forever: if at least one weekday is allowed, an allowed date exists within
7 * (number of holidays + 1) days; the search is capped there. If no weekday is allowed it raises
``NothingAllowedError`` straight away (settings validation also forbids that state).
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo


class NothingAllowedError(ValueError):
    """Contact can never be allowed with these settings (no weekday is enabled)."""


@dataclass(frozen=True)
class ContactSettings:
    timezone: str                # IANA name, e.g. "Asia/Kolkata"
    window_start: time           # local wall-clock time, inclusive
    window_end: time             # local wall-clock time, exclusive
    days: frozenset[int]         # ISO weekdays that may be contacted (Monday=1 ... Sunday=7)


def _validate(settings: ContactSettings, at_utc: datetime) -> ZoneInfo:
    if at_utc.tzinfo is None or at_utc.utcoffset() is None:
        raise ValueError("at_utc must be timezone-aware")
    if not settings.days:
        raise NothingAllowedError("no weekday is enabled, contact is never allowed")
    if any(not 1 <= day <= 7 for day in settings.days):
        raise ValueError("days must be ISO weekdays 1 to 7")
    if settings.window_start >= settings.window_end:
        raise ValueError("window_start must be before window_end (no overnight windows)")
    return ZoneInfo(settings.timezone)


def contact_allowed(
    settings: ContactSettings, holidays: Collection[date], at_utc: datetime
) -> tuple[bool, datetime]:
    zone = _validate(settings, at_utc)
    moment = at_utc.astimezone(UTC)
    local = moment.astimezone(zone)
    holiday_dates = frozenset(holidays)

    def day_is_open(day: date) -> bool:
        return day.isoweekday() in settings.days and day not in holiday_dates

    local_time = local.time().replace(tzinfo=None)
    if day_is_open(local.date()) and settings.window_start <= local_time < settings.window_end:
        return True, moment

    # Worst case: one enabled weekday, and every one of its dates for a long time is a holiday.
    last_offset = 7 * (len(holiday_dates) + 1)
    for offset in range(last_offset + 1):
        day = local.date() + timedelta(days=offset)
        if not day_is_open(day):
            continue
        if offset == 0 and local_time >= settings.window_end:
            continue  # today's window has already closed
        opens = datetime.combine(day, settings.window_start, tzinfo=zone)
        return False, opens.astimezone(UTC)
    raise NothingAllowedError("no allowed day found")  # unreachable while days is non-empty
