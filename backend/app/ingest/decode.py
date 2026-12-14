"""Hostile-input-safe decoding of one JSON line."""

import json

from app.ingest.errors import Code, IngestError

MAX_LINE = 65_536


class _Number(str):
    """A non-integer JSON number kept as written. Only money parsing accepts it."""


def _object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise IngestError(Code.DUPLICATE_KEY)
    return result


def _constant(_: str) -> None:
    raise IngestError(Code.INVALID_JSON)  # NaN, Infinity


def decode_line(line: str) -> object:
    if len(line) > MAX_LINE:
        raise IngestError(Code.LINE_TOO_LONG)
    try:
        return json.loads(
            line, object_pairs_hook=_object, parse_float=_Number, parse_constant=_constant
        )
    except IngestError:
        raise
    except (ValueError, RecursionError):
        pass  # JSONDecodeError keeps the whole line, so it must not be chained
    raise IngestError(Code.INVALID_JSON)
