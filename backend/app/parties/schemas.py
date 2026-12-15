"""Request bodies for the party endpoints -> validated column values. PURE.

Unknown fields are rejected (no mass assignment): ``id``, ``tenant_id``, ``version``,
``deleted_at``, ``merged_into_id`` and every opt-in field are in no list below. Phone, e-mail and
name go through the P6 normalizers (so a hand-typed party and an imported one look identical to
the duplicate finder); GSTIN goes through the P4 validator. Nothing here echoes a submitted
value: errors carry a field name and a fixed rule.
"""

from __future__ import annotations

import unicodedata
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from app.ingest import normalize as n
from app.ingest.errors import IngestError
from app.models.constants import LANGUAGES
from app.tenants import validation as v
from app.tenants.validation import ValidationFailure

MAX_CREDIT_DAYS = 3650  # the same limit the importer applies
MAX_NOTES = 2000
MAX_TAGS = 50
MAX_TAG_LENGTH = 40
MAX_MERGE_IDS = 50

# API field -> (database column, nullable)
FIELDS: dict[str, tuple[str, bool]] = {
    "name": ("name", False),
    "phone": ("phone_e164", True),
    "email": ("email", True),
    "gstin": ("gstin", True),
    "credit_days": ("credit_days", False),
    "language": ("language", False),
    "notes": ("notes", True),
    "tags": ("tags", False),
    "do_not_remind": ("do_not_remind", False),
}
CREATE_FIELDS = frozenset(FIELDS) - {"do_not_remind"}
PATCH_FIELDS = frozenset(FIELDS)
# Owned by the source system for an imported party: the next import would overwrite them.
SOURCE_OWNED_COLUMNS = frozenset({"name", "phone_e164", "email", "gstin", "credit_days"})
API_NAME = {column: api for api, (column, _) in FIELDS.items()}


def _fail(field: str, message: str) -> ValidationFailure:
    return ValidationFailure(field, message)


def _from_ingest(field: str, function: Callable[..., Any], *args: Any) -> Any:
    code = None
    try:
        return function(*args)
    except IngestError as error:
        code = error.code.value
    raise _fail(field, f"is not valid ({code})")  # raised outside the handler: nothing chained


def _is_blank(value: object) -> bool:
    return isinstance(value, str) and not value.strip()


def _name(value: object) -> str:
    return _from_ingest("name", n.name, value)


def _phone(value: object) -> str:
    return _from_ingest("phone", n.phone, value)


def _email(value: object) -> str:
    return _from_ingest("email", n.email, value)


def _gstin(value: object) -> str | None:
    return v.validate_gstin(value)


def _credit_days(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _fail("credit_days", "must be a whole number")
    if not 0 <= value <= MAX_CREDIT_DAYS:
        raise _fail("credit_days", f"must be between 0 and {MAX_CREDIT_DAYS}")
    return value


def _language(value: object) -> str:
    if not isinstance(value, str) or value not in LANGUAGES:
        raise _fail("language", f"must be one of {', '.join(LANGUAGES)}")
    return value


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise _fail("do_not_remind", "must be true or false")
    return value


def _notes(value: object) -> str | None:
    if not isinstance(value, str):
        raise _fail("notes", "must be text")
    text = value.replace("\r\n", "\n").strip()
    if len(text) > MAX_NOTES:
        raise _fail("notes", f"must be at most {MAX_NOTES} characters")
    for char in text:
        category = unicodedata.category(char)
        bad_control = category == "Cc" and char not in "\n\t"
        hidden = category == "Cf" and char not in "\u200c\u200d"  # Hindi/Marathi need these two
        if bad_control or hidden or category in ("Cs", "Cn"):
            raise _fail("notes", "contains characters that are not allowed")
    return text or None


def normalize_tag(value: object) -> str:
    """One tag: no control or hidden characters, NFKC, single spaces, lower case, 1 to 40 long."""
    text = _from_ingest("tags", n.text, value, MAX_TAG_LENGTH)
    tag = " ".join(unicodedata.normalize("NFKC", text).split()).lower()
    if not tag or len(tag) > MAX_TAG_LENGTH:
        raise _fail("tags", f"each tag must be 1 to {MAX_TAG_LENGTH} characters")
    return tag


def _tags(value: object) -> list[str]:
    if not isinstance(value, list | tuple):
        raise _fail("tags", "must be a list of tags")
    if len(value) > MAX_TAGS:
        raise _fail("tags", f"at most {MAX_TAGS} tags")
    seen: dict[str, None] = {}
    for item in value:
        seen.setdefault(normalize_tag(item), None)
    return list(seen)


_VALIDATORS: dict[str, Callable[[object], Any]] = {
    "name": _name,
    "phone": _phone,
    "email": _email,
    "gstin": _gstin,
    "credit_days": _credit_days,
    "language": _language,
    "notes": _notes,
    "tags": _tags,
    "do_not_remind": _flag,
}


def _mapping(payload: object, what: str) -> Mapping[str, Any]:
    if not isinstance(payload, Mapping):
        raise _fail(what, "must be a JSON object")
    return payload


def _reject_unknown(body: Mapping[str, Any], allowed: frozenset[str]) -> None:
    unknown = sorted(str(key)[:50] for key in set(body) - allowed)
    if unknown:
        raise _fail(unknown[0], "is not an accepted field")


def _one(api: str, value: object) -> object:
    nullable = FIELDS[api][1]
    if value is None or (nullable and _is_blank(value)):
        if nullable:
            return None
        raise _fail(api, "must not be empty")
    return _VALIDATORS[api](value)


def parse_create(payload: object) -> dict[str, object]:
    """Body of POST /parties -> column values (only the fields that were sent)."""
    body = _mapping(payload, "party")
    _reject_unknown(body, CREATE_FIELDS)
    if body.get("name") is None:
        raise _fail("name", "is required")
    return {FIELDS[api][0]: _one(api, body[api]) for api in FIELDS if api in body}


def parse_patch(payload: object) -> dict[str, object]:
    """Body of PATCH /parties/{id} -> column values. Only the fields sent are present."""
    body = _mapping(payload, "party")
    _reject_unknown(body, PATCH_FIELDS)
    return {FIELDS[api][0]: _one(api, body[api]) for api in FIELDS if api in body}


def parse_opt_in_body(payload: object) -> tuple[object, object]:
    """Body of POST /parties/{id}/opt-in: exactly ``source`` and ``at``. The values are checked
    by ``consent.check_opt_in``, the one place that holds the consent rules."""
    body = _mapping(payload, "opt_in")
    _reject_unknown(body, frozenset({"source", "at"}))
    for field in ("source", "at"):
        if body.get(field) is None:
            raise _fail(field, "is required")
    return body["source"], body["at"]


def _party_id(value: object, field: str) -> uuid.UUID:
    if not isinstance(value, str) or len(value) > 36:
        raise _fail(field, "must be an id")
    try:
        return uuid.UUID(value)
    except ValueError:
        pass
    raise _fail(field, "must be an id")


def parse_merge(payload: object) -> tuple[uuid.UUID, tuple[uuid.UUID, ...]]:
    """Body of POST /parties/merge: ``survivor_id`` and ``merge_ids`` (1 to 50 other parties)."""
    body = _mapping(payload, "merge")
    _reject_unknown(body, frozenset({"survivor_id", "merge_ids"}))
    survivor = _party_id(body.get("survivor_id"), "survivor_id")
    raw = body.get("merge_ids")
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_MERGE_IDS:
        raise _fail("merge_ids", f"must be a list of 1 to {MAX_MERGE_IDS} ids")
    others = [_party_id(item, "merge_ids") for item in raw]
    if len(set(others)) != len(others):
        raise _fail("merge_ids", "must not repeat an id")
    if survivor in others:
        raise _fail("merge_ids", "must not contain the survivor")
    return survivor, tuple(others)
