"""CORS allowlist parsing (pure). Default: no origins at all. Never ``*``."""

from __future__ import annotations

import re

_ORIGIN = re.compile(r"https?://[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]{1,5})?")


def parse_origins(value: str | None) -> list[str]:
    """Comma-separated origins -> a validated, lower-cased, de-duplicated list.
    Raises ValueError for ``*``, paths, wildcards or anything that is not scheme://host[:port]."""
    if not value or not value.strip():
        return []
    origins: list[str] = []
    for raw in value.split(","):
        origin = raw.strip().lower().rstrip("/") if raw.strip() != "*" else "*"
        if not origin:
            continue
        if origin == "*" or "*" in origin or not _ORIGIN.fullmatch(origin):
            raise ValueError(
                f"invalid CORS origin {raw.strip()!r}: use an exact origin like https://app.acme.in"
            )
        if origin not in origins:
            origins.append(origin)
    return origins
