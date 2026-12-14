"""Which records a batch contains, rejected ones included (they were still sent)."""

from collections.abc import Sequence

from app.ingest import normalize as n
from app.ingest.errors import IngestError

TYPES = ("party", "invoice", "payment", "credit_note", "allocation")


def present_ids(batch: Sequence[object]) -> tuple[dict[str, set[str]], bool]:
    """(source ids per type, complete). ``complete`` is False when any row cannot be identified
    or the batch is empty: then nothing may be flagged as missing."""
    ids: dict[str, set[str]] = {kind: set() for kind in TYPES}
    complete = bool(batch)
    for item in batch:
        kind = item.get("type") if isinstance(item, dict) else None
        try:
            if type(kind) is not str or kind not in ids:
                complete = False
                continue
            ids[kind].add(n.source_id(item.get("source_id")))
        except IngestError:
            complete = False
    return ids, complete
