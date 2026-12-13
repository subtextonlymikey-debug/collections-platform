"""Structured JSON logging. One JSON object per line on stdout, always with request_id."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from app.request_context import get_request_id
from app.security.redaction import RedactingFilter, redact_text

# Attributes every LogRecord has; anything else was passed via ``extra=`` and is emitted.
_RESERVED = set(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName"}


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str, environment: str, release: str) -> None:
        super().__init__()
        self._static = {"service": service, "environment": environment, "release": release}

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": get_request_id(),
            **self._static,
        }
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            # exc_text is the already-redacted text when the RedactingFilter ran; redact again
            # anyway so a formatter used without the filter cannot leak.
            text = record.exc_text or self.formatException(record.exc_info)
            payload["exception"] = redact_text(text)
        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(level: str, service: str, environment: str, release: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service, environment, release))
    handler.addFilter(RedactingFilter())  # secrets never reach the log output

    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())

    # Route uvicorn's own logs through the same JSON handler. Access logs are produced by
    # RequestContextMiddleware (with request_id), so uvicorn's access logger stays quiet.
    for name in ("uvicorn", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers[:] = []
        uvicorn_logger.propagate = True
    access = logging.getLogger("uvicorn.access")
    access.handlers[:] = []
    access.propagate = False
