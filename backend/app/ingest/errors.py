"""Error codes. Errors carry a code and a schema field name, never an input value."""

from enum import StrEnum


class Code(StrEnum):
    INVALID_JSON = "invalid_json"
    DUPLICATE_KEY = "duplicate_key"
    LINE_TOO_LONG = "line_too_long"
    UNKNOWN_TYPE = "unknown_type"
    UNKNOWN_FIELD = "unknown_field"
    PLATFORM_OWNED_FIELD = "platform_owned_field"
    MISSING_FIELD = "missing_field"
    WRONG_TYPE = "wrong_type"
    BAD_CHARACTERS = "bad_characters"
    TOO_LONG = "too_long"
    EMPTY = "empty"
    BAD_WHITESPACE = "bad_whitespace"
    PHONE_INVALID = "phone_invalid"
    EMAIL_INVALID = "email_invalid"
    GSTIN_INVALID = "gstin_invalid"
    PAN_INVALID = "pan_invalid"
    PAN_GSTIN_MISMATCH = "pan_gstin_mismatch"
    MONEY_INVALID = "money_invalid"
    MONEY_PRECISION = "money_precision"
    MONEY_TOO_LARGE = "money_too_large"
    MONEY_NEGATIVE = "money_negative"
    MONEY_NOT_POSITIVE = "money_not_positive"
    PENDING_ABOVE_ORIGINAL = "pending_above_original"
    DATE_INVALID = "date_invalid"
    TIMESTAMP_INVALID = "timestamp_invalid"
    OUT_OF_RANGE = "out_of_range"
    VALUE_NOT_ALLOWED = "value_not_allowed"
    DUPLICATE_SOURCE_ID = "duplicate_source_id"
    DUPLICATE_ALLOCATION = "duplicate_allocation"
    DUPLICATE_EXTERNAL_ID = "duplicate_external_id"
    UNKNOWN_PARTY = "unknown_party"
    UNKNOWN_INVOICE = "unknown_invoice"
    UNKNOWN_PAYMENT = "unknown_payment"
    ALLOCATION_EXCEEDS_PAYMENT = "allocation_exceeds_payment"
    DATABASE_REJECTED = "database_rejected"


class IngestError(ValueError):
    def __init__(self, code: Code, field: str | None = None) -> None:
        super().__init__(code.value if field is None else f"{code.value}: {field}")
        self.code = code
        self.field = field
