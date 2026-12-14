"""Read a JSON Lines file into a batch without trusting its size or encoding."""

from typing import BinaryIO

from app.ingest.decode import MAX_LINE, decode_line
from app.ingest.errors import Code, IngestError

_LIMIT = MAX_LINE * 4 + 4  # bytes; UTF-8 uses at most 4 per character


def read_batch(stream: BinaryIO, max_records: int) -> list[object]:
    """One item per line: the decoded object, or the IngestError for that line.
    Stops after ``max_records + 1`` lines, enough for ingest_batch to refuse the file."""
    items: list[object] = []
    while len(items) <= max_records:
        line = stream.readline(_LIMIT)
        if not line:
            break
        if len(line) == _LIMIT and not line.endswith(b"\n"):
            while line and not line.endswith(b"\n"):
                line = stream.readline(_LIMIT)
            items.append(IngestError(Code.LINE_TOO_LONG))
            continue
        try:
            text = line.decode("utf-8-sig" if not items else "utf-8").rstrip("\r\n")
            items.append(decode_line(text))
        except UnicodeDecodeError:
            items.append(IngestError(Code.INVALID_JSON))
        except IngestError as error:
            items.append(IngestError(error.code))
    return items
