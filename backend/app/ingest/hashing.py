"""Content hash of the source-owned fields, in a fixed order."""

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal

from app.ingest.schema import SCHEMA_VERSION, Allocation, CreditNote, Invoice, Party, Payment

# The order is part of the hash. Changing it requires a new SCHEMA_VERSION.
HASH_FIELDS: dict[type, tuple[str, ...]] = {
    Party: ("name", "phone", "email", "gstin", "credit_days"),
    Invoice: (
        "party_source_id",
        "invoice_number",
        "invoice_date",
        "due_date",
        "original_amount",
        "pending_amount",
        "currency",
        "status",
    ),
    Payment: ("party_source_id", "amount", "method", "received_at", "external_id", "reference"),
    CreditNote: (
        "party_source_id",
        "invoice_source_id",
        "number",
        "amount",
        "issued_on",
        "reason",
    ),
    Allocation: ("payment_source_id", "invoice_source_id", "amount"),
}


def _plain(value: object) -> object:
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    if isinstance(value, datetime | date):
        return value.isoformat()  # datetimes are already UTC
    return value


def content_hash(record) -> str:
    payload = [
        SCHEMA_VERSION,
        type(record).__name__,
        [_plain(getattr(record, field)) for field in HASH_FIELDS[type(record)]],
    ]
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
