"""Remove secrets from anything that could be logged, stored or sent to an error tracker.

Two entry points share one set of rules:

* ``redact_value`` walks dicts, lists and tuples. A value is replaced when its KEY looks sensitive
  (password, token, secret, authorization, cookie, api key, key_hash, logo ...), bytes never pass
  through, and strings are scrubbed for secrets embedded in text.
* ``redact_text`` scrubs a string: ``Bearer`` tokens, ``password=...`` / ``"token": "..."`` pairs,
  credentials inside URLs and sensitive query parameters.

LIMITS (also in docs/security.md): this is pattern based. A secret printed with no key name and no
recognisable shape (for example a bare random string in a message) cannot be detected. The rule is
therefore "do not log secrets"; this layer is the safety net, not the policy.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any

REDACTED = "[redacted]"
MAX_DEPTH = 8
MAX_STRING = 2000

# Key names that mark a value as sensitive (matched case-insensitively as a substring).
_SENSITIVE_KEY = re.compile(
    r"pass(word|wd)?|token|secret|authorization|cookie|api[-_]?key|apikey|key[-_]?hash|"
    r"private[-_]?key|credential|^logo$|^session$|set-cookie|x-api-key",
    re.IGNORECASE,
)

_NAMES = r"(?:password|passwd|pwd|token|secret|authorization|cookie|api[-_]?key|apikey|key_hash)"
# key=value, key: value, "key": "value", 'key': 'value'  (value up to whitespace/quote/&/,/;)
_PAIR = re.compile(
    rf"""(?P<key>["']?[\w.-]*{_NAMES}[\w.-]*["']?)(?P<sep>\s*[=:]\s*)"""
    rf"""(?P<value>"[^"]*"|'[^']*'|[^\s"'&,;)}}\]]+)""",
    re.IGNORECASE,
)
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}")
_URL_CREDENTIALS = re.compile(
    r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)(?P<user>[^/\s:@]+):(?P<pw>[^/\s@]+)@"
)
_SENSITIVE_QUERY = re.compile(
    rf"(?P<lead>[?&])(?P<key>[\w.-]*{_NAMES}[\w.-]*)=(?P<value>[^&\s#]*)", re.IGNORECASE
)


def is_sensitive_key(key: object) -> bool:
    return isinstance(key, str) and bool(_SENSITIVE_KEY.search(key))


def redact_text(text: str) -> str:
    if len(text) > MAX_STRING:
        text = text[:MAX_STRING] + "...[truncated]"
    text = _URL_CREDENTIALS.sub(lambda m: f"{m['scheme']}{m['user']}:{REDACTED}@", text)
    text = _SENSITIVE_QUERY.sub(lambda m: f"{m['lead']}{m['key']}={REDACTED}", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} {REDACTED}", text)

    def pair(match: re.Match[str]) -> str:
        value = match["value"]
        quote = value[0] if value[:1] in ("'", '"') else ""
        return f"{match['key']}{match['sep']}{quote}{REDACTED}{quote}"

    return _PAIR.sub(pair, text)


def _hides(key: object, item: object) -> bool:
    """A sensitive key hides its value. One exception: ``logo`` holding a dict or None is the
    size/type metadata P4 records (bytes are replaced by their size whatever the key)."""
    if not is_sensitive_key(key):
        return False
    is_logo_metadata = (
        isinstance(key, str)
        and key.lower() == "logo"
        and (item is None or isinstance(item, Mapping))
    )
    return not is_logo_metadata


def redact_value(value: Any, *, _depth: int = 0) -> Any:
    """A redacted COPY of ``value``; the input is never modified."""
    if _depth > MAX_DEPTH:
        return REDACTED
    if isinstance(value, bytes | bytearray | memoryview):
        return {"redacted": "binary", "size": len(value)}
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {
            key: (REDACTED if _hides(key, item) else redact_value(item, _depth=_depth + 1))
            for key, item in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [redact_value(item, _depth=_depth + 1) for item in value]
    return value


# LogRecord attributes that are not user data.
_STANDARD = set(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName"}


class RedactingFilter(logging.Filter):
    """Scrubs the message, its arguments and every ``extra=`` field of every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # a broken format string must never crash logging
            message = str(record.msg)
        record.msg = redact_text(message)
        record.args = ()
        for key, value in list(record.__dict__.items()):
            if key in _STANDARD or key.startswith("_"):
                continue
            record.__dict__[key] = REDACTED if is_sensitive_key(key) else redact_value(value)
        if record.exc_info and record.exc_info[1] is not None:
            # Exception text can carry secrets (for example a failing connection URL).
            # exc_info stays (formatters still show the failure); the cached text is redacted.
            record.exc_text = redact_text(logging.Formatter().formatException(record.exc_info))
        return True


# --- Sentry ---

_SENSITIVE_HEADERS = {"authorization", "cookie", "set-cookie", "x-api-key", "proxy-authorization"}


def scrub_sentry_event(event: dict[str, Any], hint: object = None) -> dict[str, Any]:
    """``before_send``: remove credentials, cookies, bodies and query strings from the request,
    and redact anything else that looks secret."""
    request = event.get("request")
    if isinstance(request, dict):
        headers = request.get("headers")
        if isinstance(headers, dict):
            request["headers"] = {
                k: (REDACTED if k.lower() in _SENSITIVE_HEADERS else v) for k, v in headers.items()
            }
        elif isinstance(headers, list):
            request["headers"] = [
                [k, REDACTED if str(k).lower() in _SENSITIVE_HEADERS else v] for k, v in headers
            ]
        for name in ("cookies", "data"):
            if name in request:
                request[name] = REDACTED
        if request.get("query_string"):
            request["query_string"] = REDACTED
        if isinstance(request.get("url"), str):
            request["url"] = redact_text(request["url"])
    for section in ("extra", "contexts", "breadcrumbs", "exception", "message", "logentry"):
        if section in event:
            event[section] = redact_value(event[section])
    event.pop("user", None)  # send_default_pii stays off; never forward a user object either
    return event


def scrub_sentry_breadcrumb(crumb: dict[str, Any], hint: object = None) -> dict[str, Any] | None:
    """``before_breadcrumb``: request bodies and credentials never become breadcrumbs."""
    data = crumb.get("data")
    if isinstance(data, dict):
        dropped = {"body", "request_body", "query"}
        crumb["data"] = {
            k: REDACTED if (is_sensitive_key(k) or k in dropped) else redact_value(v)
            for k, v in data.items()
        }
    if isinstance(crumb.get("message"), str):
        crumb["message"] = redact_text(crumb["message"])
    return crumb
