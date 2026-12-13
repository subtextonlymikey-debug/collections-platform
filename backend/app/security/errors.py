"""The error body used by every P5 control. ONE function, so the shape is defined in one place.

It is the same shape P3 uses ({"error": {"code", "message"}}); tests pin both.
Messages are fixed text: they never include submitted values, ids or stack traces.
"""

from __future__ import annotations

from typing import Any


def error_body(code: str, message: str) -> dict[str, Any]:
    """P3's shape, exactly. The request id is in the X-Request-ID response header."""
    return {"error": {"code": code, "message": message}}


class SecurityError(Exception):
    """Raised by P5 dependencies; one exception handler turns it into the standard body."""

    def __init__(
        self, status: int, code: str, message: str, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}


def rate_limited(retry_after: int) -> SecurityError:
    return SecurityError(
        429, "rate_limited", "Too many requests. Try again later.",
        {"Retry-After": str(retry_after)},
    )  # fmt: skip


def rate_limit_unavailable() -> SecurityError:
    return SecurityError(
        503, "temporarily_unavailable",
        "The service is temporarily unavailable. Try again shortly.", {"Retry-After": "5"},
    )  # fmt: skip
