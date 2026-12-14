"""Optional raw payload kept on the sync run: scrubbed and size capped. Never logged."""

import json

MAX_RAW_BYTES = 64 * 1024
MAX_DEPTH = 20
_SECRET_PARTS = ("password", "secret", "token", "apikey", "privatekey", "authorization")


def _scrub(value: object, depth: int) -> object:
    if depth > MAX_DEPTH:
        return None
    if isinstance(value, dict):
        return {
            str(key): _scrub(item, depth + 1)
            for key, item in value.items()
            if not any(p in str(key).lower().replace("_", "").replace("-", "")
                       for p in _SECRET_PARTS)
        }
    if isinstance(value, list | tuple):
        return [_scrub(item, depth + 1) for item in value]
    return value


def prepare_raw(value: object) -> object:
    """JSON-safe copy without secret-looking keys, or a marker if it cannot be stored."""
    try:
        encoded = json.dumps(_scrub(value, 0), ensure_ascii=False, allow_nan=False, default=str)
        size = len(encoded.encode("utf-8"))
    except (TypeError, ValueError, RecursionError):
        return {"dropped": "not storable"}
    if size > MAX_RAW_BYTES:
        return {"truncated": True, "size": size}
    if "\\u0000" in encoded:  # JSONB cannot hold NUL
        return {"dropped": "not storable"}
    return json.loads(encoded)
