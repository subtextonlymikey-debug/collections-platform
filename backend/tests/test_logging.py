from __future__ import annotations

import json
import logging
import sys

from app.logging_config import JsonFormatter
from app.request_context import request_id_ctx


def make_record(**extra) -> logging.LogRecord:
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "hello %s", ("world",), None)
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_json_line_has_core_fields_and_request_id():
    token = request_id_ctx.set("req-1")
    try:
        line = JsonFormatter("backend", "local", "dev").format(make_record(status=200))
    finally:
        request_id_ctx.reset(token)
    data = json.loads(line)
    assert data["message"] == "hello world"
    assert data["level"] == "info"
    assert data["request_id"] == "req-1"
    assert data["service"] == "backend"
    assert data["status"] == 200
    assert data["timestamp"].endswith("+00:00")


def test_request_id_is_null_outside_request():
    data = json.loads(JsonFormatter("backend", "local", "dev").format(make_record()))
    assert data["request_id"] is None


def test_exception_is_included():
    try:
        raise ValueError("boom")
    except ValueError:
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "bad", (), sys.exc_info())
    data = json.loads(JsonFormatter("backend", "local", "dev").format(record))
    assert "ValueError: boom" in data["exception"]
