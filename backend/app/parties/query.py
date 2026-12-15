"""GET /parties and GET /parties/duplicates query parameters, and the list cursor. PURE.

Strict, like GET /audit: an unknown or repeated parameter is refused, every value is validated,
nothing is echoed back. The cursor holds only the id of the last row returned (no personal data
in a URL); the service looks that row up to find the position.
"""

from __future__ import annotations

import base64
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from app.ingest import normalize as n
from app.ingest.errors import IngestError
from app.models.constants import LANGUAGES
from app.parties import schemas
from app.tenants import validation as v
from app.tenants.validation import ValidationFailure

LIST_PARAMS = frozenset(
    {"q", "phone", "gstin", "language", "can_message", "do_not_remind", "tag", "include_deleted",
     "cursor", "limit"}
)  # fmt: skip
DUPLICATE_PARAMS = frozenset({"reason", "limit"})
DEFAULT_LIMIT = 50
MAX_LIMIT = 100
MAX_PREFIX_LENGTH = 100
_CURSOR = re.compile(r"[A-Za-z0-9_-]{1,100}")
_BOOLEANS = {"true": True, "false": False}


class PartyQueryError(ValidationFailure):
    """A refused parameter: a field name and a fixed rule (answered as a 422)."""


@dataclass(frozen=True, repr=False)  # repr=False: filters can hold a phone number or a name
class PartyQuery:
    prefix: str | None = None
    phone: str | None = None
    gstin: str | None = None
    language: str | None = None
    can_message: bool | None = None
    do_not_remind: bool | None = None
    tag: str | None = None
    include_deleted: bool = False
    cursor: uuid.UUID | None = None
    limit: int = DEFAULT_LIMIT


def encode_cursor(party_id: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(f"p1:{party_id}".encode()).decode().rstrip("=")


def decode_cursor(value: str) -> uuid.UUID:
    if not _CURSOR.fullmatch(value):
        raise PartyQueryError("cursor", "is not valid")
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode("ascii")
        if not raw.startswith("p1:"):
            raise ValueError
        return uuid.UUID(raw[3:])
    except (ValueError, UnicodeDecodeError):
        pass
    raise PartyQueryError("cursor", "is not valid")


def prefix_upper_bound(prefix: str) -> str | None:
    """The smallest string greater than every string that starts with ``prefix`` (code point
    order, which is the byte order of UTF-8 and so of the text_pattern_ops index). The search
    is ``name_lower >= prefix AND name_lower < bound``. None if no such bound exists."""
    chars = list(prefix)
    while chars:
        code = ord(chars[-1])
        if code >= 0x10FFFF:
            chars.pop()
            continue
        code += 1
        if 0xD800 <= code <= 0xDFFF:  # surrogates are not characters
            code = 0xE000
        chars[-1] = chr(code)
        return "".join(chars)
    return None


def _pairs(pairs: Iterable[tuple[str, str]], allowed: frozenset[str]) -> dict[str, str]:
    params: dict[str, str] = {}
    for key, value in pairs:
        if key not in allowed:
            raise PartyQueryError(key[:50], "is not an accepted parameter")
        if key in params:
            raise PartyQueryError(key, "may only be given once")
        if value == "":
            raise PartyQueryError(key, "must not be empty")
        params[key] = value
    return params


def _flag(params: dict[str, str], name: str) -> bool | None:
    if name not in params:
        return None
    if params[name] not in _BOOLEANS:
        raise PartyQueryError(name, "must be true or false")
    return _BOOLEANS[params[name]]


def _limit(params: dict[str, str]) -> int:
    if "limit" not in params:
        return DEFAULT_LIMIT
    text = params["limit"]
    if not re.fullmatch(r"[0-9]{1,4}", text) or not 1 <= int(text) <= MAX_LIMIT:
        raise PartyQueryError("limit", f"must be a whole number from 1 to {MAX_LIMIT}")
    return int(text)


def _ingest(field: str, function, *args):
    code = None
    try:
        return function(*args)
    except IngestError as error:
        code = error.code.value
    raise PartyQueryError(field, f"is not valid ({code})")


def parse_party_query(pairs: Iterable[tuple[str, str]]) -> PartyQuery:
    params = _pairs(pairs, LIST_PARAMS)
    prefix = phone = gstin = language = tag = cursor = None
    if "q" in params:
        prefix = _ingest("q", n.name, params["q"], MAX_PREFIX_LENGTH).lower()
    if "phone" in params:
        phone = _ingest("phone", n.phone, params["phone"])
    if "gstin" in params:
        try:
            gstin = v.validate_gstin(params["gstin"])
        except ValidationFailure as error:
            raise PartyQueryError("gstin", error.message) from None
    if "language" in params:
        if params["language"] not in LANGUAGES:
            raise PartyQueryError("language", f"must be one of {', '.join(LANGUAGES)}")
        language = params["language"]
    if "tag" in params:
        try:
            tag = schemas.normalize_tag(params["tag"])
        except ValidationFailure as error:
            raise PartyQueryError("tag", error.message) from None
    if "cursor" in params:
        cursor = decode_cursor(params["cursor"])
    include_deleted = _flag(params, "include_deleted")
    return PartyQuery(
        prefix=prefix, phone=phone, gstin=gstin, language=language,
        can_message=_flag(params, "can_message"), do_not_remind=_flag(params, "do_not_remind"),
        tag=tag, include_deleted=bool(include_deleted), cursor=cursor, limit=_limit(params),
    )  # fmt: skip


def parse_duplicate_query(pairs: Iterable[tuple[str, str]]) -> tuple[str | None, int]:
    """(reason or None for all, maximum number of groups)."""
    params = _pairs(pairs, DUPLICATE_PARAMS)
    reason = params.get("reason")
    if reason is not None and reason not in ("phone", "gstin", "name"):
        raise PartyQueryError("reason", "must be phone, gstin or name")
    return reason, _limit(params)
