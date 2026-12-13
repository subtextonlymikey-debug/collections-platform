"""Table-driven tests for the pure contact-window helper (no database, no clock)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.tenants.contact_window import ContactSettings, NothingAllowedError, contact_allowed

IST = "Asia/Kolkata"
NY = "America/New_York"
MON_TO_SAT = frozenset({1, 2, 3, 4, 5, 6})
EVERY_DAY = frozenset(range(1, 8))

KOLKATA = ContactSettings(IST, time(9, 0), time(19, 0), MON_TO_SAT)
NEW_YORK = ContactSettings(NY, time(9, 0), time(19, 0), EVERY_DAY)


def local(zone: str, y: int, m: int, d: int, hh: int = 0, mm: int = 0) -> datetime:
    """A wall-clock time in ``zone`` as an aware UTC datetime (how callers pass 'now')."""
    return datetime(y, m, d, hh, mm, tzinfo=ZoneInfo(zone)).astimezone(UTC)


# 2026-12-07 is a Monday.
MON, TUE, WED, THU, FRI, SAT, SUN = (date(2026, 12, 7) + timedelta(days=i) for i in range(7))


def ist(day: date, hh: int, mm: int = 0) -> datetime:
    return local(IST, day.year, day.month, day.day, hh, mm)


def test_the_test_calendar_is_right():
    assert [d.isoweekday() for d in (MON, TUE, WED, THU, FRI, SAT, SUN)] == [1, 2, 3, 4, 5, 6, 7]


# --- every weekday at midday ---


@pytest.mark.parametrize(
    ("day", "allowed"),
    [(MON, True), (TUE, True), (WED, True), (THU, True), (FRI, True), (SAT, True), (SUN, False)],
)
def test_every_weekday_at_midday(day, allowed):
    now = ist(day, 12)
    result, next_moment = contact_allowed(KOLKATA, [], now)
    assert result is allowed
    if allowed:
        assert next_moment == now
    else:
        assert next_moment == ist(MON + timedelta(days=7), 9)  # Sunday -> next Monday 09:00


# --- exact boundaries ---


@pytest.mark.parametrize(
    ("hh", "mm", "allowed", "next_day", "next_hour"),
    [
        (8, 59, False, MON, 9),     # one minute before opening: opens today
        (9, 0, True, None, None),   # start is INCLUSIVE
        (9, 1, True, None, None),
        (18, 59, True, None, None),
        (19, 0, False, TUE, 9),     # end is EXCLUSIVE: closed from 19:00, opens tomorrow
        (19, 1, False, TUE, 9),
        (0, 0, False, MON, 9),
        (23, 59, False, TUE, 9),
    ],
)
def test_window_boundaries_on_a_monday(hh, mm, allowed, next_day, next_hour):
    now = ist(MON, hh, mm)
    result, next_moment = contact_allowed(KOLKATA, [], now)
    assert result is allowed
    assert next_moment == (now if allowed else ist(next_day, next_hour))


def test_saturday_evening_skips_sunday_to_monday():
    result, next_moment = contact_allowed(KOLKATA, [], ist(SAT, 19, 0))
    assert (result, next_moment) == (False, ist(MON + timedelta(days=7), 9))


def test_early_sunday_morning_waits_for_monday():
    result, next_moment = contact_allowed(KOLKATA, [], ist(SUN, 1))
    assert (result, next_moment) == (False, ist(MON + timedelta(days=7), 9))


# --- holidays ---


@pytest.mark.parametrize(
    ("holidays", "now", "expected_next"),
    [
        ({TUE}, ist(MON, 19), ist(WED, 9)),                      # holiday on the next day
        ({MON}, ist(MON, 12), ist(TUE, 9)),                      # holiday today, mid-window
        ({MON}, ist(MON, 8), ist(TUE, 9)),                       # holiday today, before opening
        ({TUE, WED, THU}, ist(MON, 20), ist(FRI, 9)),            # consecutive holidays
        ({TUE, WED, THU, FRI, SAT}, ist(MON, 20), ist(MON + timedelta(days=7), 9)),  # to Monday
        ({SAT, MON + timedelta(days=7)}, ist(FRI, 20), ist(TUE + timedelta(days=7), 9)),
        ({SUN}, ist(SAT, 20), ist(MON + timedelta(days=7), 9)),  # holiday on an already-closed day
        ({date(2030, 1, 1)}, ist(MON, 19), ist(TUE, 9)),         # far-away holiday changes nothing
    ],
)
def test_holidays(holidays, now, expected_next):
    result, next_moment = contact_allowed(KOLKATA, holidays, now)
    assert result is False
    assert next_moment == expected_next


def test_a_holiday_blocks_the_whole_local_day_inside_the_window():
    assert contact_allowed(KOLKATA, [WED], ist(WED, 12))[0] is False
    assert contact_allowed(KOLKATA, [], ist(WED, 12))[0] is True


def test_the_holiday_is_judged_on_the_tenants_local_date_not_the_utc_date():
    # Wednesday 02:00 IST is still Tuesday 20:30 UTC: the holiday on WED must apply locally.
    now = ist(WED, 2)
    assert now.date() == TUE  # in UTC it is still Tuesday
    assert contact_allowed(KOLKATA, [WED], now) == (False, ist(THU, 9))


# --- several days ahead / long searches ---


def test_result_several_days_ahead():
    monday_only = ContactSettings(IST, time(9, 0), time(19, 0), frozenset({1}))
    result, next_moment = contact_allowed(monday_only, [], ist(TUE, 10))
    assert (result, next_moment) == (False, ist(MON + timedelta(days=7), 9))


def test_three_weeks_ahead_with_one_enabled_weekday_and_holidays():
    monday_only = ContactSettings(IST, time(9, 0), time(19, 0), frozenset({1}))
    holidays = {MON + timedelta(days=7 * n) for n in (1, 2)}
    result, next_moment = contact_allowed(monday_only, holidays, ist(MON, 20))
    assert (result, next_moment) == (False, ist(MON + timedelta(days=21), 9))


def test_the_search_bound_is_enough_for_the_maximum_200_holidays():
    """One weekday enabled, 200 consecutive Mondays are holidays: still found, no endless loop."""
    monday_only = ContactSettings(IST, time(9, 0), time(19, 0), frozenset({1}))
    holidays = {MON + timedelta(days=7 * n) for n in range(1, 201)}
    result, next_moment = contact_allowed(monday_only, holidays, ist(MON, 20))
    assert (result, next_moment) == (False, ist(MON + timedelta(days=7 * 201), 9))


def test_nothing_is_ever_allowed_raises_a_clear_error_instead_of_looping():
    never = ContactSettings(IST, time(9, 0), time(19, 0), frozenset())
    with pytest.raises(NothingAllowedError):
        contact_allowed(never, [], ist(MON, 12))


# --- time zones ---


def test_asia_kolkata_has_no_daylight_saving_so_9am_is_always_0330_utc():
    for month in (1, 3, 6, 10, 12):
        opens = local(IST, 2026, month, 15, 9)
        assert (opens.hour, opens.minute) == (3, 30)


def test_utc_input_is_converted_to_the_tenant_zone():
    # 03:30 UTC Monday = 09:00 IST Monday: window opens exactly now.
    now = datetime(2026, 12, 7, 3, 30, tzinfo=UTC)
    assert contact_allowed(KOLKATA, [], now) == (True, now)
    just_before = now - timedelta(minutes=1)
    assert contact_allowed(KOLKATA, [], just_before) == (False, now)


def test_new_york_spring_forward_keeps_9am_local():
    # DST starts Sunday 2026-03-08. Saturday evening EST (UTC-5) -> Sunday 09:00 EDT (UTC-4).
    now = local(NY, 2026, 3, 7, 20)
    result, next_moment = contact_allowed(NEW_YORK, [], now)
    assert result is False
    assert next_moment == datetime(2026, 3, 8, 13, 0, tzinfo=UTC)  # 09:00 EDT = 13:00 UTC
    assert next_moment.astimezone(ZoneInfo(NY)).strftime("%H:%M %Z") == "09:00 EDT"


def test_new_york_fall_back_keeps_9am_local():
    # DST ends Sunday 2026-11-01. Saturday evening EDT (UTC-4) -> Sunday 09:00 EST (UTC-5).
    now = local(NY, 2026, 10, 31, 20)
    result, next_moment = contact_allowed(NEW_YORK, [], now)
    assert result is False
    assert next_moment == datetime(2026, 11, 1, 14, 0, tzinfo=UTC)  # 09:00 EST = 14:00 UTC
    assert next_moment.astimezone(ZoneInfo(NY)).strftime("%H:%M %Z") == "09:00 EST"


@pytest.mark.parametrize(
    ("moment_utc", "allowed"),
    [
        (datetime(2026, 3, 7, 13, 59, tzinfo=UTC), False),   # 08:59 EST, day before the change
        (datetime(2026, 3, 7, 14, 0, tzinfo=UTC), True),     # 09:00 EST
        (datetime(2026, 3, 8, 12, 59, tzinfo=UTC), False),   # 08:59 EDT, day of the change
        (datetime(2026, 3, 8, 13, 0, tzinfo=UTC), True),     # 09:00 EDT
        (datetime(2026, 3, 8, 22, 59, tzinfo=UTC), True),    # 18:59 EDT
        (datetime(2026, 3, 8, 23, 0, tzinfo=UTC), False),    # 19:00 EDT
    ],
)
def test_new_york_window_edges_around_the_clock_change(moment_utc, allowed):
    assert contact_allowed(NEW_YORK, [], moment_utc)[0] is allowed


def test_holiday_across_the_clock_change():
    # Sunday 2026-03-08 (the DST day) is a holiday: Saturday evening goes to Monday 09:00 EDT.
    saturday_evening = local(NY, 2026, 3, 7, 20)
    result, next_moment = contact_allowed(NEW_YORK, [date(2026, 3, 8)], saturday_evening)
    assert result is False
    assert next_moment == datetime(2026, 3, 9, 13, 0, tzinfo=UTC)


# --- platform limits ---


def test_window_at_the_platform_limits_08_to_21():
    widest = ContactSettings(IST, time(8, 0), time(21, 0), EVERY_DAY)
    assert contact_allowed(widest, [], ist(MON, 7, 59))[0] is False
    assert contact_allowed(widest, [], ist(MON, 8, 0))[0] is True
    assert contact_allowed(widest, [], ist(MON, 20, 59))[0] is True
    assert contact_allowed(widest, [], ist(MON, 21, 0)) == (False, ist(TUE, 8))


def test_one_hour_window():
    narrow = ContactSettings(IST, time(8, 0), time(9, 0), EVERY_DAY)
    assert contact_allowed(narrow, [], ist(MON, 8, 59))[0] is True
    assert contact_allowed(narrow, [], ist(MON, 9, 0)) == (False, ist(TUE, 8))


# --- misuse ---


def test_naive_datetime_is_refused():
    with pytest.raises(ValueError):
        contact_allowed(KOLKATA, [], datetime(2026, 12, 7, 12, 0))


@pytest.mark.parametrize(
    "settings",
    [
        ContactSettings(IST, time(19, 0), time(9, 0), MON_TO_SAT),     # overnight window
        ContactSettings(IST, time(9, 0), time(9, 0), MON_TO_SAT),
        ContactSettings(IST, time(9, 0), time(19, 0), frozenset({0})),
        ContactSettings(IST, time(9, 0), time(19, 0), frozenset({8})),
    ],
)
def test_invalid_settings_are_refused(settings):
    with pytest.raises(ValueError):
        contact_allowed(settings, [], ist(MON, 12))


def test_the_function_does_not_read_a_clock():
    """Same inputs, same answer: it depends only on its arguments."""
    now = ist(WED, 12)
    assert contact_allowed(KOLKATA, [], now) == contact_allowed(KOLKATA, [], now)


@pytest.mark.parametrize(
    ("zone", "hour", "utc_date_differs"),
    [
        ("Pacific/Auckland", 12, True),
        ("America/Los_Angeles", 18, True),
        ("Asia/Kolkata", 12, False),
    ],
)
def test_holiday_uses_the_local_date_even_when_the_utc_date_is_different(
    zone, hour, utc_date_differs
):
    """Inside the window, on a holiday, in a zone whose local date differs from the UTC date:
    still not allowed. (Auckland noon on 8 Dec is 23:00 UTC on 7 Dec; Los Angeles 18:00 on 8 Dec
    is 02:00 UTC on 9 Dec.)"""
    settings = ContactSettings(zone, time(9, 0), time(19, 0), EVERY_DAY)
    holiday = date(2026, 12, 8)
    now = local(zone, 2026, 12, 8, hour)
    assert (now.date() != holiday) is utc_date_differs
    assert contact_allowed(settings, [], now) == (True, now)
    allowed, next_moment = contact_allowed(settings, [holiday], now)
    assert allowed is False
    assert next_moment == local(zone, 2026, 12, 9, 9)


def test_weekday_uses_the_local_date_even_when_the_utc_date_is_different():
    # Auckland Monday 12:00 is Sunday 23:00 UTC. Mon-only settings must allow it.
    monday_only = ContactSettings("Pacific/Auckland", time(9, 0), time(19, 0), frozenset({1}))
    now = local("Pacific/Auckland", 2026, 12, 7, 12)
    assert now.isoweekday() == 7  # Sunday in UTC
    assert contact_allowed(monday_only, [], now) == (True, now)
