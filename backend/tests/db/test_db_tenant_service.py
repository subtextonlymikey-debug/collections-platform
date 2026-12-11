"""The service layer behind the P4 endpoints, on a real PostgreSQL as the RUNTIME role.

It is exercised through tenant_session(), so row level security is in force: a tenant id that is
not the caller's finds nothing (the routes turn that into 404).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time

import pytest

from app.db import tenant_session
from app.tenants import service
from app.tenants.payloads import parse_company, parse_holidays, parse_settings
from app.tenants.service import HolidayExists, ResourceNotFound, StaleVersion
from app.tenants.validation import ValidationFailure

PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(range(64))
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF" + bytes(range(64))
SETTINGS = {
    "timezone": "Asia/Kolkata", "default_language": "hi", "default_credit_days": 45,
    "financial_year_start_month": 1, "contact_window_start": "10:00",
    "contact_window_end": "18:00", "contact_days": [1, 2, 3, 4, 5],
}  # fmt: skip
COMPANY = {"legal_name": "Acme Traders Pvt Ltd", "display_name": "Acme Traders"}


def run(db, tenant, function, *args, **kwargs):
    with tenant_session(tenant.id, engine=db.app_engine) as session:
        return function(session, tenant.id, *args, **kwargs)


def company(db, tenant):
    return run(db, tenant, service.get_company)


# --- tenant ---


def test_get_tenant_returns_name_slug_status_plan_and_no_ids(migrated_db, tenant_a):
    view = run(migrated_db, tenant_a, service.get_tenant)
    assert set(view) == {"name", "slug", "status", "plan"}
    assert view["slug"] == tenant_a.slug
    assert view["status"] == "active"


# --- company profile ---


def test_update_company_changes_fields_bumps_version_and_records_old_and_new(
    migrated_db, tenant_a
):
    _view, version = company(migrated_db, tenant_a)
    change = run(
        migrated_db, tenant_a, service.update_company, expected_version=version,
        values=parse_company({**COMPANY, "city": "Pune", "state_code": "27"}),
        user_id=tenant_a.user_id,
    )  # fmt: skip
    assert change.changed is True
    assert change.version == version + 1
    assert change.after["city"] == "Pune"
    assert change.before["city"] is None
    assert change.after["display_name"] == "Acme Traders"
    assert set(change.before) == set(change.after)
    view, new_version = company(migrated_db, tenant_a)
    assert new_version == version + 1
    assert (view["city"], view["state_code"]) == ("Pune", "27")


def test_update_company_keeps_the_tenant_name_equal_to_the_display_name(migrated_db, tenant_a):
    _view, version = company(migrated_db, tenant_a)
    run(migrated_db, tenant_a, service.update_company, expected_version=version,
        values=parse_company({**COMPANY, "display_name": "Brand New Name"}),
        user_id=None)  # fmt: skip
    assert run(migrated_db, tenant_a, service.get_tenant)["name"] == "Brand New Name"


def test_update_company_records_who_changed_it(migrated_db, tenant_a):
    _view, version = company(migrated_db, tenant_a)
    run(migrated_db, tenant_a, service.update_company, expected_version=version,
        values=parse_company(COMPANY), user_id=tenant_a.user_id)  # fmt: skip
    from sqlalchemy import select

    from app.models import TenantProfile

    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        assert session.execute(select(TenantProfile.updated_by)).scalar_one() == tenant_a.user_id


def test_a_save_that_changes_nothing_does_not_bump_the_version_or_make_an_event(
    migrated_db, tenant_a
):
    _view, version = company(migrated_db, tenant_a)
    values = parse_company(COMPANY)
    first = run(migrated_db, tenant_a, service.update_company, expected_version=version,
                values=values, user_id=None)  # fmt: skip
    second = run(migrated_db, tenant_a, service.update_company, expected_version=first.version,
                 values=values, user_id=None)  # fmt: skip
    assert first.changed is True
    assert second.changed is False
    assert second.version == first.version
    assert (second.before, second.after) == ({}, {})


def test_stale_version_is_refused_and_changes_nothing(migrated_db, tenant_a):
    _view, version = company(migrated_db, tenant_a)
    run(migrated_db, tenant_a, service.update_company, expected_version=version,
        values=parse_company({**COMPANY, "city": "First"}), user_id=None)  # fmt: skip
    with pytest.raises(StaleVersion) as error:
        run(migrated_db, tenant_a, service.update_company, expected_version=version,
            values=parse_company({**COMPANY, "city": "Second"}), user_id=None)  # fmt: skip
    assert error.value.current_version == version + 1
    assert company(migrated_db, tenant_a)[0]["city"] == "First"


def test_two_clients_with_the_same_version_only_the_first_wins(migrated_db, tenant_a):
    """Both read version N inside their own transaction; the second UPDATE finds zero rows."""
    _view, version = company(migrated_db, tenant_a)
    engine = migrated_db.app_engine
    with tenant_session(tenant_a.id, engine=engine) as first, tenant_session(
        tenant_a.id, engine=engine
    ) as second:
        first_row = service._profile(first, tenant_a.id)
        second_row = service._profile(second, tenant_a.id)
        assert first_row.version == second_row.version == version
        service._update_profile(first, tenant_a.id, version, {"city": "First"}, None)
        first.commit()  # the first writer is done
        with pytest.raises(StaleVersion):
            service._update_profile(second, tenant_a.id, version, {"city": "Second"}, None)
    assert company(migrated_db, tenant_a)[0]["city"] == "First"


def test_another_tenants_profile_is_not_found_not_forbidden(migrated_db, tenant_a, tenant_b):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        with pytest.raises(ResourceNotFound):
            service.get_company(session, tenant_b.id)
        with pytest.raises(ResourceNotFound):
            service.update_company(session, tenant_b.id, expected_version=1,
                                   values=parse_company(COMPANY), user_id=None)  # fmt: skip
    assert company(migrated_db, tenant_b)[0]["legal_name"] != "Acme Traders Pvt Ltd"


def test_company_view_never_contains_the_logo_bytes(migrated_db, tenant_a):
    _view, version = company(migrated_db, tenant_a)
    run(migrated_db, tenant_a, service.set_logo, data=PNG, declared_type="image/png",
        expected_version=version, user_id=None)  # fmt: skip
    view, _ = company(migrated_db, tenant_a)
    assert view["has_logo"] is True
    assert view["logo_content_type"] == "image/png"
    assert "logo" not in view
    assert not any(isinstance(value, (bytes, bytearray)) for value in view.values())


# --- logo ---


def test_logo_round_trip_png_then_replace_with_jpeg_then_delete(migrated_db, tenant_a):
    _view, version = company(migrated_db, tenant_a)
    first = run(migrated_db, tenant_a, service.set_logo, data=PNG, declared_type="image/png",
                expected_version=version, user_id=tenant_a.user_id)  # fmt: skip
    assert first.before == {"logo": None}
    assert first.after == {"logo": {"size": len(PNG), "content_type": "image/png"}}
    assert run(migrated_db, tenant_a, service.get_logo) == (PNG, "image/png")

    second = run(migrated_db, tenant_a, service.set_logo, data=JPEG, declared_type=None,
                 expected_version=first.version, user_id=None)  # fmt: skip
    assert second.before == first.after
    assert second.after == {"logo": {"size": len(JPEG), "content_type": "image/jpeg"}}
    assert run(migrated_db, tenant_a, service.get_logo) == (JPEG, "image/jpeg")

    removed = run(migrated_db, tenant_a, service.delete_logo, user_id=None)
    assert removed.before == second.after
    assert removed.after == {"logo": None}
    with pytest.raises(ResourceNotFound):
        run(migrated_db, tenant_a, service.get_logo)
    with pytest.raises(ResourceNotFound):
        run(migrated_db, tenant_a, service.delete_logo, user_id=None)


def test_logo_changes_never_carry_the_bytes(migrated_db, tenant_a):
    _view, version = company(migrated_db, tenant_a)
    change = run(migrated_db, tenant_a, service.set_logo, data=PNG, declared_type="image/png",
                 expected_version=version, user_id=None)  # fmt: skip

    def has_bytes(value):
        if isinstance(value, (bytes, bytearray)):
            return True
        if isinstance(value, dict):
            return any(has_bytes(v) for v in value.values())
        return False

    assert not has_bytes(change.before)
    assert not has_bytes(change.after)
    assert PNG.hex() not in repr(change)


@pytest.mark.parametrize(
    ("data", "declared"),
    [(b"<svg xmlns='http://www.w3.org/2000/svg'/>", "image/svg+xml"), (b"text.png", "image/png"),
     (PNG, "image/jpeg"), (b"", "image/png"), (PNG + b"\x00" * 262144, "image/png")],
)
def test_bad_logo_is_refused_and_leaves_the_profile_untouched(
    migrated_db, tenant_a, data, declared
):
    _view, version = company(migrated_db, tenant_a)
    with pytest.raises(ValidationFailure):
        run(migrated_db, tenant_a, service.set_logo, data=data, declared_type=declared,
            expected_version=version, user_id=None)  # fmt: skip
    assert company(migrated_db, tenant_a)[1] == version
    assert company(migrated_db, tenant_a)[0]["has_logo"] is False


def test_logo_upload_with_a_stale_version_is_refused(migrated_db, tenant_a):
    _view, version = company(migrated_db, tenant_a)
    run(migrated_db, tenant_a, service.update_company, expected_version=version,
        values=parse_company({**COMPANY, "city": "Pune"}), user_id=None)  # fmt: skip
    with pytest.raises(StaleVersion):
        run(migrated_db, tenant_a, service.set_logo, data=PNG, declared_type="image/png",
            expected_version=version, user_id=None)  # fmt: skip
    with pytest.raises(ResourceNotFound):
        run(migrated_db, tenant_a, service.get_logo)


def test_another_tenants_logo_is_not_found(migrated_db, tenant_a, tenant_b):
    _view, version = company(migrated_db, tenant_b)
    run(migrated_db, tenant_b, service.set_logo, data=PNG, declared_type="image/png",
        expected_version=version, user_id=None)  # fmt: skip
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        with pytest.raises(ResourceNotFound):
            service.get_logo(session, tenant_b.id)
        with pytest.raises(ResourceNotFound):
            service.delete_logo(session, tenant_b.id, user_id=None)
    assert run(migrated_db, tenant_b, service.get_logo)[0] == PNG


# --- settings ---


def test_settings_default_view_and_update(migrated_db, tenant_a):
    view, version = run(migrated_db, tenant_a, service.get_settings_row)
    assert (view["timezone"], view["default_language"], view["default_credit_days"]) == (
        "Asia/Kolkata", "en", 30
    )
    assert (view["contact_window_start"], view["contact_window_end"]) == ("09:00", "19:00")
    assert view["contact_days"] == [1, 2, 3, 4, 5, 6]

    change = run(migrated_db, tenant_a, service.update_settings, expected_version=version,
                 values=parse_settings(SETTINGS), user_id=tenant_a.user_id)  # fmt: skip
    assert change.changed is True and change.version == version + 1
    assert change.before["default_language"] == "en"
    assert change.after["default_language"] == "hi"
    assert change.after["contact_days"] == [1, 2, 3, 4, 5]
    assert "timezone" not in change.after  # unchanged fields are not in the event
    new_view, _ = run(migrated_db, tenant_a, service.get_settings_row)
    assert new_view["contact_window_start"] == "10:00"
    assert new_view["default_credit_days"] == 45


def test_settings_stale_version_and_cross_tenant(migrated_db, tenant_a, tenant_b):
    _view, version = run(migrated_db, tenant_a, service.get_settings_row)
    run(migrated_db, tenant_a, service.update_settings, expected_version=version,
        values=parse_settings(SETTINGS), user_id=None)  # fmt: skip
    with pytest.raises(StaleVersion):
        run(migrated_db, tenant_a, service.update_settings, expected_version=version,
            values=parse_settings({**SETTINGS, "default_language": "mr"}),
            user_id=None)  # fmt: skip
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        with pytest.raises(ResourceNotFound):
            service.update_settings(session, tenant_b.id, expected_version=1,
                                    values=parse_settings(SETTINGS), user_id=None)  # fmt: skip
    assert run(migrated_db, tenant_b, service.get_settings_row)[0]["default_language"] == "en"


# --- holidays ---


def test_holidays_add_list_delete(migrated_db, tenant_a):
    items = parse_holidays([
        {"holiday_date": "2026-12-25", "name": "Christmas"},
        {"holiday_date": "2026-12-08", "name": "Local holiday"},
    ])  # fmt: skip
    change = run(migrated_db, tenant_a, service.add_holidays, items)
    assert [h["holiday_date"] for h in change.after["added"]] == ["2026-12-25", "2026-12-08"]
    listed = run(migrated_db, tenant_a, service.list_holidays)
    assert [h["holiday_date"] for h in listed] == ["2026-10-20", "2026-12-08", "2026-12-25"]

    removed = run(migrated_db, tenant_a, service.delete_holiday, date(2026, 12, 8))
    assert removed.before == {"holiday_date": "2026-12-08", "name": "Local holiday"}
    with pytest.raises(ResourceNotFound):
        run(migrated_db, tenant_a, service.delete_holiday, date(2026, 12, 8))


def test_adding_an_existing_date_is_a_conflict_and_adds_nothing(migrated_db, tenant_a):
    items = parse_holidays([
        {"holiday_date": "2031-01-01", "name": "New"},
        {"holiday_date": "2026-10-20", "name": "Already there"},  # the fixture's Diwali
    ])  # fmt: skip
    with pytest.raises(HolidayExists) as error:
        run(migrated_db, tenant_a, service.add_holidays, items)
    assert error.value.day == date(2026, 10, 20)
    dates = [h["holiday_date"] for h in run(migrated_db, tenant_a, service.list_holidays)]
    assert "2031-01-01" not in dates  # all or nothing


def test_the_200_holiday_limit_through_the_service(migrated_db, tenant_a):
    def batch(start: int, count: int):
        return parse_holidays([
            {"holiday_date": date.fromordinal(start + i).isoformat(), "name": "h"}
            for i in range(count)
        ])  # fmt: skip

    run(migrated_db, tenant_a, service.add_holidays, batch(750000, 199))  # 1 + 199 = 200
    with pytest.raises(ValidationFailure) as error:
        run(migrated_db, tenant_a, service.add_holidays, batch(760000, 1))
    assert error.value.field == "holidays"
    assert len(run(migrated_db, tenant_a, service.list_holidays)) == 200


def test_another_tenants_holidays_are_invisible_and_cannot_be_deleted(
    migrated_db, tenant_a, tenant_b
):
    run(migrated_db, tenant_b, service.add_holidays, parse_holidays(
        {"holiday_date": "2031-05-05", "name": "B only"}))  # fmt: skip
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        assert service.list_holidays(session, tenant_b.id) == []
        with pytest.raises(ResourceNotFound):
            service.delete_holiday(session, tenant_b.id, date(2031, 5, 5))
    assert len(run(migrated_db, tenant_b, service.list_holidays)) == 2


# --- contact window, end to end ---


def test_contact_window_check_uses_this_tenants_settings_and_holidays(migrated_db, tenant_a):
    _view, version = run(migrated_db, tenant_a, service.get_settings_row)
    run(migrated_db, tenant_a, service.update_settings, expected_version=version,
        values=parse_settings({**SETTINGS, "contact_window_start": "09:00",
                               "contact_window_end": "19:00",
                               "contact_days": [1, 2, 3, 4, 5, 6]}), user_id=None)  # fmt: skip
    monday_noon = datetime(2026, 12, 7, 6, 30, tzinfo=UTC)   # 12:00 IST, Monday
    before = run(migrated_db, tenant_a, service.check_contact_window, monday_noon)
    assert before == (True, monday_noon)

    run(migrated_db, tenant_a, service.add_holidays, parse_holidays(
        {"holiday_date": "2026-12-07", "name": "Local closure"}))  # fmt: skip
    allowed, next_moment = run(migrated_db, tenant_a, service.check_contact_window, monday_noon)
    assert allowed is False
    assert next_moment == datetime(2026, 12, 8, 3, 30, tzinfo=UTC)  # Tuesday 09:00 IST
    assert next_moment.astimezone(UTC).time() == time(3, 30)


def test_contact_window_check_for_another_tenant_is_not_found(migrated_db, tenant_a, tenant_b):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        with pytest.raises(ResourceNotFound):
            service.check_contact_window(session, tenant_b.id, datetime(2026, 12, 7, tzinfo=UTC))
