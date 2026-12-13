"""Secrets never survive redaction: dict keys, nested data, text, URLs, log records, Sentry."""

from __future__ import annotations

import io
import json
import logging

import pytest

from app.logging_config import JsonFormatter
from app.security.redaction import (
    REDACTED,
    RedactingFilter,
    redact_text,
    redact_value,
    scrub_sentry_breadcrumb,
    scrub_sentry_event,
)

SECRETS = ["hunter2-Password!", "tok_live_abcdef123456", "s3cr3t-value-xyz", "AKIAIOSFODNN7EXAMPLE"]


def leaked(value) -> bool:
    text = json.dumps(value, default=str)
    return any(secret in text for secret in SECRETS)


# --- redact_value ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    ["password", "Password", "new_password", "token", "access_token", "refresh_token", "secret",
     "client_secret", "key_hash", "api_key", "apikey", "X-API-Key", "Authorization", "cookie",
     "Set-Cookie", "private_key", "logo", "credentials"],
)
def test_sensitive_keys_are_replaced(key):
    assert redact_value({key: SECRETS[0], "name": "Acme"}) == {key: REDACTED, "name": "Acme"}


def test_nested_dicts_lists_and_tuples_are_walked():
    data = {"a": [{"b": ({"password": SECRETS[0]},)}], "c": {"d": {"token": SECRETS[1]}}}
    assert not leaked(redact_value(data))


def test_bytes_never_pass_through_only_their_size_does():
    assert redact_value({"file": b"\x89PNG" + b"\x00" * 100}) == {
        "file": {"redacted": "binary", "size": 104}
    }
    assert redact_value(bytearray(b"abc")) == {"redacted": "binary", "size": 3}


def test_the_input_is_not_modified():
    original = {"password": SECRETS[0], "nested": {"token": SECRETS[1]}}
    redact_value(original)
    assert original["password"] == SECRETS[0]
    assert original["nested"]["token"] == SECRETS[1]


def test_harmless_values_are_kept():
    data = {"name": "Acme", "count": 3, "ok": True, "none": None, "list": [1, 2]}
    assert redact_value(data) == data


def test_very_deep_structures_are_cut_off_not_recursed_forever():
    deep: dict = {}
    cursor = deep
    for _ in range(50):
        cursor["x"] = {}
        cursor = cursor["x"]
    cursor["password"] = SECRETS[0]
    assert not leaked(redact_value(deep))


# --- redact_text -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        f"login failed password={SECRETS[0]} for user",
        f'payload {{"password": "{SECRETS[0]}", "x": 1}}',
        f"payload {{'token': '{SECRETS[1]}'}}",
        f"Authorization: Bearer {SECRETS[1]}",
        f"Authorization: Basic {SECRETS[2]}",
        f"GET /x?api_key={SECRETS[3]}&page=2",
        f"GET /x?page=2&access_token={SECRETS[1]}",
        f"connecting to postgresql://app:{SECRETS[0]}@db:5432/x",
        f"header x-api-key: {SECRETS[3]}",
        f"client_secret = {SECRETS[2]}",
    ],
)
def test_text_secrets_are_removed(text):
    assert not leaked(redact_text(text)), redact_text(text)


def test_text_keeps_the_rest_of_the_message_readable():
    out = redact_text("user a@b.in failed login password=hunter2 from api")
    assert "user a@b.in failed login" in out
    assert "from api" in out
    assert "hunter2" not in out


def test_url_keeps_scheme_and_host_but_not_the_password():
    out = redact_text("postgresql://app:supersecret@db:5432/x")
    assert out.startswith("postgresql://app:")
    assert out.endswith("@db:5432/x")
    assert "supersecret" not in out


def test_huge_strings_are_truncated():
    assert len(redact_text("a" * 100_000)) < 2100


# --- logging filter ---------------------------------------------------------------------------


def capture(*records_to_log) -> list[dict]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactingFilter())
    handler.setFormatter(JsonFormatter("backend", "local", "test"))
    logger = logging.getLogger("test.redaction." + str(id(stream)))
    logger.handlers[:] = [handler]
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    for func in records_to_log:
        func(logger)
    return [line for line in stream.getvalue().splitlines() if line]


def test_filter_redacts_message_arguments_and_extras():
    lines = capture(
        lambda log: log.info("login password=%s", SECRETS[0]),
        lambda log: log.info("event", extra={"token": SECRETS[1], "ok": "fine"}),
        lambda log: log.info("event", extra={"payload": {"api_key": SECRETS[3], "n": 1}}),
        lambda log: log.info("url %s", f"https://u:{SECRETS[2]}@h/p"),
    )
    assert len(lines) == 4
    assert not leaked(lines)
    records = [json.loads(line) for line in lines]
    assert records[1]["token"] == REDACTED  # the extra field really was rendered, and redacted
    assert records[1]["ok"] == "fine"
    assert records[2]["payload"]["api_key"] == REDACTED
    assert records[2]["payload"]["n"] == 1


def test_filter_redacts_exception_text():
    def boom(log):
        try:
            raise RuntimeError(f"cannot connect postgresql://app:{SECRETS[0]}@db/x")
        except RuntimeError:
            log.exception("db failed")

    lines = capture(boom)
    assert lines
    assert not leaked(lines)
    record = json.loads(lines[0])
    assert record["message"] == "db failed"
    assert "RuntimeError" in record["exception"]  # the failure is visible, the secret is not


def test_the_filter_alone_redacts_exception_text_for_any_formatter():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactingFilter())
    handler.setFormatter(logging.Formatter("%(message)s"))  # a plain formatter, not the JSON one
    logger = logging.getLogger("test.redaction.plain")
    logger.handlers[:] = [handler]
    logger.propagate = False
    try:
        raise RuntimeError(f"cannot connect postgresql://app:{SECRETS[0]}@db/x")
    except RuntimeError:
        logger.exception("db failed")
    assert "RuntimeError" in stream.getvalue()
    assert not leaked(stream.getvalue())


def test_the_json_formatter_redacts_exceptions_even_without_the_filter():
    try:
        raise RuntimeError(f"password={SECRETS[0]}")
    except RuntimeError:
        import sys

        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "x", (), sys.exc_info())
    line = JsonFormatter("backend", "local", "test").format(record)
    assert not leaked(line)


def test_filter_survives_a_broken_format_string():
    lines = capture(lambda log: log.info("bad %s %s", "only-one"))
    assert json.loads(lines[0])["message"] == "bad %s %s"  # no crash, message kept


def test_filter_never_drops_a_record():
    assert RedactingFilter().filter(logging.makeLogRecord({"msg": "x"})) is True


# --- Sentry ------------------------------------------------------------------------------------


def test_sentry_event_loses_credentials_cookies_bodies_and_query_strings():
    event = {
        "request": {
            "url": f"https://api/x?token={SECRETS[1]}",
            "headers": {"Authorization": f"Bearer {SECRETS[1]}", "Cookie": "sid=abc",
                        "X-API-Key": SECRETS[3], "Accept": "application/json"},
            "cookies": {"sid": "abc"},
            "data": {"password": SECRETS[0]},
            "query_string": f"token={SECRETS[1]}",
        },
        "extra": {"password": SECRETS[0], "note": f"password={SECRETS[2]}"},
        "user": {"email": "a@b.in", "ip_address": "1.2.3.4"},
        "exception": {"values": [{"value": f"failed postgresql://u:{SECRETS[0]}@h/x"}]},
        "breadcrumbs": {"values": [{"message": f"api_key={SECRETS[3]}"}]},
    }
    cleaned = scrub_sentry_event(event)
    assert not leaked(cleaned)
    assert cleaned["request"]["headers"]["Accept"] == "application/json"
    assert cleaned["request"]["headers"]["Authorization"] == REDACTED
    assert cleaned["request"]["cookies"] == REDACTED
    assert cleaned["request"]["data"] == REDACTED
    assert "user" not in cleaned


def test_sentry_event_with_list_style_headers():
    event = {"request": {"headers": [["Authorization", f"Bearer {SECRETS[1]}"], ["Host", "x"]]}}
    cleaned = scrub_sentry_event(event)
    assert not leaked(cleaned)
    assert ["Host", "x"] in cleaned["request"]["headers"]


def test_sentry_event_without_a_request_is_fine():
    assert scrub_sentry_event({"message": "hello"}) == {"message": "hello"}


def test_sentry_breadcrumb_drops_bodies_and_secrets():
    crumb = {"message": f"POST password={SECRETS[0]}",
             "data": {"body": {"password": SECRETS[0]}, "url": "/login", "token": SECRETS[1],
                      "query": f"api_key={SECRETS[3]}"}}  # fmt: skip
    cleaned = scrub_sentry_breadcrumb(crumb)
    assert not leaked(cleaned)
    assert cleaned["data"]["url"] == "/login"
