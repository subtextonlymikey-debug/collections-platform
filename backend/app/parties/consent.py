"""The consent rule: may we message this party? PURE. P19 calls ``can_message`` before every
message; the opt-in checks below are the only rules for recording a consent.

can_message is true only if the party is not deleted, has a phone, has opted in, the opt-in was
given for the CURRENT phone number, and ``do_not_remind`` is off. Otherwise it is false with ONE
reason, the first rule that fails, in this order: deleted, no_phone, no_opt_in, phone_changed,
do_not_remind. (``phone_changed`` also covers a consent recorded before P7: it was never tied to
a number, so it never counts.)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from app.models.constants import OPT_IN_SOURCES_ACCEPTED
from app.tenants import payloads
from app.tenants.validation import ValidationFailure

MIN_OPT_IN_AT = datetime(2010, 1, 1, tzinfo=UTC)


class Reason(StrEnum):
    DELETED = "deleted"
    NO_PHONE = "no_phone"
    NO_OPT_IN = "no_opt_in"
    PHONE_CHANGED = "phone_changed"
    DO_NOT_REMIND = "do_not_remind"


@dataclass(frozen=True, repr=False)  # repr=False: a phone number must never reach a log
class ConsentFacts:
    deleted: bool
    phone: str | None
    whatsapp_opt_in: bool
    opt_in_phone: str | None
    do_not_remind: bool


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: Reason | None = None


def can_message(facts: ConsentFacts) -> Decision:
    if facts.deleted:
        return Decision(False, Reason.DELETED)
    if facts.phone is None:
        return Decision(False, Reason.NO_PHONE)
    if not facts.whatsapp_opt_in:
        return Decision(False, Reason.NO_OPT_IN)
    if facts.opt_in_phone != facts.phone:
        return Decision(False, Reason.PHONE_CHANGED)
    if facts.do_not_remind:
        return Decision(False, Reason.DO_NOT_REMIND)
    return Decision(True)


@dataclass(frozen=True)
class OptIn:
    source: str
    at: datetime  # UTC


def check_opt_in(source: object, at: object, now: datetime) -> OptIn:
    """The rules for recording a consent: a source from the fixed list, and a moment with a UTC
    offset that is not in the future (``now`` is passed in; this module has no clock)."""
    if not isinstance(source, str) or source not in OPT_IN_SOURCES_ACCEPTED:
        raise ValidationFailure("source", f"must be one of {', '.join(OPT_IN_SOURCES_ACCEPTED)}")
    if isinstance(at, datetime):
        if at.tzinfo is None or at.utcoffset() is None:
            raise ValidationFailure("at", "must include a UTC offset")
        moment = at.astimezone(UTC)
    else:
        moment = payloads.parse_at_utc(at if isinstance(at, str) else None).astimezone(UTC)
    if moment > now:
        raise ValidationFailure("at", "must not be in the future")
    if moment < MIN_OPT_IN_AT:
        raise ValidationFailure("at", "is too far in the past")
    return OptIn(source, moment)
