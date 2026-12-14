"""Pure normalizers. Each returns a canonical value or raises IngestError."""

import re
import unicodedata
from datetime import UTC, date, datetime
from decimal import Decimal

from app.ingest.errors import Code, IngestError

MAX_MONEY = Decimal("999999999999.99")  # NUMERIC(14,2)
CENT = Decimal("0.01")

_MOBILE = re.compile(r"[6-9][0-9]{9}")
_MONEY = re.compile(r"-?[0-9]+(\.[0-9]+)?")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?"
    r"(Z|[+-][0-9]{2}:[0-9]{2})"
)
_EMAIL = re.compile(
    r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}"
)
# Invisible or reordering characters. U+200C and U+200D are deliberately absent:
# Hindi and Marathi spelling uses them.
_HIDDEN = frozenset(
    "\u200b\u200e\u200f\u2028\u2029\u202a\u202b\u202c\u202d\u202e"
    "\u2060\u2066\u2067\u2068\u2069\ufeff"
)


def text(value: object, max_length: int = 200) -> str:
    """Accept a real string without control, hidden, surrogate or unassigned characters."""
    if type(value) is not str:
        raise IngestError(Code.WRONG_TYPE)
    if len(value) > max_length:
        raise IngestError(Code.TOO_LONG)
    for char in value:
        # Unassigned (Cn) is rejected so a later Unicode version cannot change a hash.
        if char in _HIDDEN or unicodedata.category(char) in ("Cc", "Cs", "Cn"):
            raise IngestError(Code.BAD_CHARACTERS)
    if not value.strip():
        raise IngestError(Code.EMPTY)
    return value


def source_id(value: object) -> str:
    """Identity key: kept verbatim. Padding is rejected, not silently trimmed."""
    result = text(value)
    if result != result.strip():
        raise IngestError(Code.BAD_WHITESPACE)
    return result


def name(value: object, max_length: int = 200) -> str:
    result = " ".join(unicodedata.normalize("NFKC", text(value, max_length)).split())
    if len(result) > max_length:  # NFKC can expand a string
        raise IngestError(Code.TOO_LONG)
    if not result:
        raise IngestError(Code.EMPTY)
    return result


def phone(value: object) -> str:
    digits = text(value, 20).replace(" ", "")
    if digits.startswith("+91"):
        digits = digits[3:]
    elif len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if not _MOBILE.fullmatch(digits):
        raise IngestError(Code.PHONE_INVALID)
    return f"+91{digits}"


def email(value: object) -> str:
    result = text(value, 254).strip()
    if not _EMAIL.fullmatch(result) or len(result.partition("@")[0]) > 64:
        raise IngestError(Code.EMAIL_INVALID)
    return result.lower()


def money(value: object, *, positive: bool = False) -> Decimal:
    """Exact decimal from a string, int or Decimal. Floats and exponents are rejected."""
    if isinstance(value, bool) or not isinstance(value, str | int | Decimal):
        raise IngestError(Code.WRONG_TYPE)
    if isinstance(value, int) and abs(value) > MAX_MONEY:
        raise IngestError(Code.MONEY_TOO_LARGE)
    raw = str(value)
    if len(raw) > 40:
        raise IngestError(Code.MONEY_TOO_LARGE)
    if not _MONEY.fullmatch(raw):
        raise IngestError(Code.MONEY_INVALID)
    if len(raw.partition(".")[2]) > 2:
        raise IngestError(Code.MONEY_PRECISION)
    if raw.startswith("-"):
        raise IngestError(Code.MONEY_NEGATIVE)
    result = Decimal(raw)
    if result > MAX_MONEY:
        raise IngestError(Code.MONEY_TOO_LARGE)
    if positive and not result:
        raise IngestError(Code.MONEY_NOT_POSITIVE)
    return result.quantize(CENT)


def day(value: object) -> date:
    raw = text(value, 10)
    if _DATE.fullmatch(raw):
        try:
            return date.fromisoformat(raw)
        except ValueError:
            pass  # raise outside the handler so the value is not chained
    raise IngestError(Code.DATE_INVALID)


def timestamp(value: object) -> datetime:
    raw = text(value, 40)
    if _TIMESTAMP.fullmatch(raw):
        try:
            return datetime.fromisoformat(raw).astimezone(UTC)
        except (ValueError, OverflowError):
            pass
    raise IngestError(Code.TIMESTAMP_INVALID)
