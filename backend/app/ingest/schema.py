"""Canonical records, schema_version 1.

Every field except source_id, source_updated_at and pan is source-owned and hashed.
Platform-owned fields are not in any schema.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from app.ingest import normalize as n
from app.ingest.errors import Code, IngestError

SCHEMA_VERSION = 1

PLATFORM_OWNED = frozenset(
    {
        "whatsapp_opt_in",
        "opt_in_source",
        "opt_in_at",
        "do_not_remind",
        "notes",
        "tags",
        "language",
        "promise_to_pay_date",
    }
)
METHODS = ("upi", "bank", "cash", "cheque", "other")
SOURCE_STATUSES = ("open", "partial", "paid", "written_off", "cancelled")  # not disputed


@dataclass(frozen=True)
class TaxChecks:
    """Adapters over validate_gstin / validate_pan from app.tenants.validation.

    Injected so this package never copies P4 rules. Each returns the canonical value
    or raises ValueError.
    """

    gstin: Callable[[str], str]
    pan: Callable[[str], str]


# repr=False everywhere: a record must never print personal data into a log.
@dataclass(frozen=True, kw_only=True, repr=False)
class Party:
    source_id: str
    name: str
    phone: str | None = None
    email: str | None = None
    gstin: str | None = None
    pan: str | None = None  # validated and cross-checked, never stored
    credit_days: int | None = None
    source_updated_at: datetime | None = None


@dataclass(frozen=True, kw_only=True, repr=False)
class Invoice:
    source_id: str
    party_source_id: str
    invoice_number: str
    invoice_date: date
    due_date: date
    original_amount: Decimal
    pending_amount: Decimal
    status: str
    currency: str = "INR"
    source_updated_at: datetime | None = None


@dataclass(frozen=True, kw_only=True, repr=False)
class Payment:
    source_id: str
    party_source_id: str
    amount: Decimal
    method: str
    received_at: datetime
    external_id: str | None = None
    reference: str | None = None
    source_updated_at: datetime | None = None


@dataclass(frozen=True, kw_only=True, repr=False)
class CreditNote:
    source_id: str
    party_source_id: str
    number: str
    amount: Decimal
    issued_on: date
    invoice_source_id: str | None = None
    reason: str | None = None
    source_updated_at: datetime | None = None


@dataclass(frozen=True, kw_only=True, repr=False)
class Allocation:
    source_id: str
    payment_source_id: str
    invoice_source_id: str
    amount: Decimal
    source_updated_at: datetime | None = None


Record = Party | Invoice | Payment | CreditNote | Allocation


def _choice(allowed: tuple[str, ...]) -> Callable[[object], str]:
    def check(value: object) -> str:
        result = n.text(value, 20)
        if result not in allowed:
            raise IngestError(Code.VALUE_NOT_ALLOWED)
        return result

    return check


def _credit_days(value: object) -> int:
    if type(value) is not int:
        raise IngestError(Code.WRONG_TYPE)
    if not 0 <= value <= 3650:
        raise IngestError(Code.OUT_OF_RANGE)
    return value


def _tax(check: Callable[[str], str], code: Code) -> Callable[[object], str]:
    def run(value: object) -> str:
        raw = n.text(value, 30)
        try:
            return check(raw)
        except ValueError:
            pass  # P4 messages may contain the value
        raise IngestError(code)

    return run


def _positive(value: object) -> Decimal:
    return n.money(value, positive=True)


def _short(value: object) -> str:
    return n.name(value, 100)


def _long(value: object) -> str:
    return n.name(value, 500)


# type -> (class, required parsers, optional parsers)
_SPECS: dict[str, tuple[type, dict, dict]] = {
    "party": (
        Party,
        {"name": n.name},
        {"phone": n.phone, "email": n.email, "credit_days": _credit_days},
    ),
    "invoice": (
        Invoice,
        {
            "party_source_id": n.source_id,
            "invoice_number": _short,
            "invoice_date": n.day,
            "due_date": n.day,
            "original_amount": n.money,
            "pending_amount": n.money,
            "status": _choice(SOURCE_STATUSES),
        },
        {"currency": _choice(("INR",))},
    ),
    "payment": (
        Payment,
        {
            "party_source_id": n.source_id,
            "amount": _positive,
            "method": _choice(METHODS),
            "received_at": n.timestamp,
        },
        {"external_id": _short, "reference": _short},
    ),
    "credit_note": (
        CreditNote,
        {"party_source_id": n.source_id, "number": _short, "amount": n.money,
         "issued_on": n.day},
        {"invoice_source_id": n.source_id, "reason": _long},
    ),
    "allocation": (
        Allocation,
        {"payment_source_id": n.source_id, "invoice_source_id": n.source_id,
         "amount": _positive},
        {},
    ),
}


def parse_record(data: object, checks: TaxChecks) -> Record:
    """Validate one decoded object. A JSON null optional field means absent."""
    if not isinstance(data, dict):
        raise IngestError(Code.WRONG_TYPE)
    kind = data.get("type")
    if type(kind) is not str or kind not in _SPECS:
        raise IngestError(Code.UNKNOWN_TYPE, "type")
    version = data.get("schema_version", SCHEMA_VERSION)
    if type(version) is not int or version != SCHEMA_VERSION:
        raise IngestError(Code.VALUE_NOT_ALLOWED, "schema_version")

    cls, required, optional = _SPECS[kind]
    required = {"source_id": n.source_id, **required}
    optional = {"source_updated_at": n.timestamp, **optional}
    if kind == "party":
        optional["gstin"] = _tax(checks.gstin, Code.GSTIN_INVALID)
        optional["pan"] = _tax(checks.pan, Code.PAN_INVALID)

    extra = set(data) - set(required) - set(optional) - {"type", "schema_version"}
    if extra & PLATFORM_OWNED:
        raise IngestError(Code.PLATFORM_OWNED_FIELD, min(extra & PLATFORM_OWNED))
    if extra:
        raise IngestError(Code.UNKNOWN_FIELD)  # the key itself could be personal data

    values = {}
    for field, parser in (required | optional).items():
        if data.get(field) is None:
            if field in required:
                raise IngestError(Code.MISSING_FIELD, field)
            continue
        try:
            values[field] = parser(data[field])
        except IngestError as error:
            failure = error.code
        else:
            continue
        raise IngestError(failure, field)

    record = cls(**values)
    if isinstance(record, Invoice) and record.pending_amount > record.original_amount:
        raise IngestError(Code.PENDING_ABOVE_ORIGINAL, "pending_amount")
    if (
        isinstance(record, Party)
        and record.gstin
        and record.pan
        and record.gstin[2:12] != record.pan
    ):
        raise IngestError(Code.PAN_GSTIN_MISMATCH, "pan")
    return record


def warnings_for(record: Record) -> tuple[str, ...]:
    if isinstance(record, Invoice) and record.due_date < record.invoice_date:
        return ("due_before_issue",)
    return ()
