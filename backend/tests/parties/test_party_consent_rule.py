"""The consent rule and the opt-in checks: pure, table driven, no database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.models import constants
from app.parties.consent import (
    MIN_OPT_IN_AT,
    ConsentFacts,
    Reason,
    can_message,
    check_opt_in,
)
from app.tenants.validation import ValidationFailure

A, B = "+919876543210", "+919876543211"
NOW = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


def facts(**changes) -> ConsentFacts:
    base = {"deleted": False, "phone": A, "whatsapp_opt_in": True, "opt_in_phone": A,
            "do_not_remind": False}  # fmt: skip
    return ConsentFacts(**{**base, **changes})


@pytest.mark.parametrize(
    ("changes", "allowed", "reason"),
    [
        ({}, True, None),
        ({"deleted": True}, False, Reason.DELETED),
        ({"phone": None}, False, Reason.NO_PHONE),
        ({"phone": None, "opt_in_phone": None}, False, Reason.NO_PHONE),
        ({"whatsapp_opt_in": False}, False, Reason.NO_OPT_IN),
        ({"whatsapp_opt_in": False, "opt_in_phone": None}, False, Reason.NO_OPT_IN),
        ({"opt_in_phone": B}, False, Reason.PHONE_CHANGED),
        ({"opt_in_phone": None}, False, Reason.PHONE_CHANGED),  # consent from before P7
        ({"do_not_remind": True}, False, Reason.DO_NOT_REMIND),
    ],
)
def test_every_reason_code(changes, allowed, reason):
    decision = can_message(facts(**changes))
    assert (decision.allowed, decision.reason) == (allowed, reason)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        # the first failing rule wins: deleted, no_phone, no_opt_in, phone_changed, do_not_remind
        ({"deleted": True, "phone": None, "whatsapp_opt_in": False, "do_not_remind": True},
         Reason.DELETED),
        ({"phone": None, "whatsapp_opt_in": False, "do_not_remind": True}, Reason.NO_PHONE),
        ({"whatsapp_opt_in": False, "opt_in_phone": B, "do_not_remind": True},
         Reason.NO_OPT_IN),
        ({"opt_in_phone": B, "do_not_remind": True}, Reason.PHONE_CHANGED),
    ],
)
def test_one_reason_in_a_fixed_order(changes, reason):
    assert can_message(facts(**changes)).reason is reason


def test_a_changed_phone_ends_the_consent_even_if_changed_back_and_forth():
    assert can_message(facts(phone=B)).reason is Reason.PHONE_CHANGED
    assert can_message(facts(phone=A)).allowed is True


def test_the_reason_values_are_the_documented_codes():
    assert {r.value for r in Reason} == {
        "deleted", "no_phone", "no_opt_in", "phone_changed", "do_not_remind",
    }  # fmt: skip


def test_a_fact_sheet_never_prints_a_phone_number():
    assert A not in repr(facts()) and A not in str(facts())


# ----- opt-in source list and time ---------------------------------------------------------


def test_the_database_list_is_the_accepted_list_plus_the_legacy_label():
    accepted, legacy = constants.OPT_IN_SOURCES_ACCEPTED, constants.OPT_IN_SOURCE_LEGACY
    assert constants.OPT_IN_SOURCES == (*accepted, legacy)
    assert constants.OPT_IN_SOURCE_LEGACY not in constants.OPT_IN_SOURCES_ACCEPTED
    assert set(constants.OPT_IN_SOURCES_ACCEPTED) == {
        "customer_reply", "signed_form", "website_form", "verbal_recorded", "imported_confirmed",
    }  # fmt: skip


@pytest.mark.parametrize("source", constants.OPT_IN_SOURCES_ACCEPTED)
def test_every_accepted_source_passes(source):
    result = check_opt_in(source, "2026-12-14T09:00:00Z", NOW)
    assert result.source == source and result.at == datetime(2026, 12, 14, 9, tzinfo=UTC)


@pytest.mark.parametrize(
    "source",
    [constants.OPT_IN_SOURCE_LEGACY, "", "Signed_Form", "form", "seed", None, 7, ["signed_form"]],
)
def test_other_sources_are_refused(source):
    with pytest.raises(ValidationFailure) as error:
        check_opt_in(source, "2026-12-14T09:00:00Z", NOW)
    assert error.value.field == "source"


@pytest.mark.parametrize(
    "at",
    [None, 5, "", "yesterday", "2026-12-14", "2026-12-14T09:00:00", "2026-13-01T00:00:00Z",
     "2026-12-14 09:00:00Z", datetime(2026, 12, 14, 9, 0)],
)
def test_a_time_needs_a_real_moment_with_an_offset(at):
    with pytest.raises(ValidationFailure) as error:
        check_opt_in("signed_form", at, NOW)
    assert error.value.field == "at"


def test_a_time_in_the_future_is_refused_but_now_and_the_past_are_fine():
    ist = timezone(timedelta(hours=5, minutes=30))
    with pytest.raises(ValidationFailure):
        check_opt_in("signed_form", "2026-12-15T10:00:01Z", NOW)
    with pytest.raises(ValidationFailure):
        check_opt_in("signed_form", "2026-12-15T15:31:00+05:30", NOW)  # 10:01 UTC
    assert check_opt_in("signed_form", "2026-12-15T10:00:00Z", NOW).at == NOW
    assert check_opt_in("signed_form", datetime(2026, 12, 15, 15, 30, tzinfo=ist), NOW).at == NOW
    assert check_opt_in("signed_form", "2026-12-15T15:00:00+05:30", NOW).at == NOW - timedelta(
        minutes=30
    )


def test_an_absurdly_old_time_is_refused():
    with pytest.raises(ValidationFailure):
        check_opt_in("signed_form", "1999-01-01T00:00:00Z", NOW)
    assert check_opt_in("signed_form", MIN_OPT_IN_AT, NOW).at == MIN_OPT_IN_AT


def test_error_messages_never_echo_the_input():
    with pytest.raises(ValidationFailure) as error:
        check_opt_in("secret-source-value", "2026-12-14T09:00:00Z", NOW)
    assert "secret-source-value" not in str(error.value)
