"""What a merge keeps on the survivor. PURE: the database moves the rows, this decides the
survivor's platform-owned fields.

* ``do_not_remind`` becomes true if ANY party had it;
* ``tags`` are the union (survivor's first, then the others in id order), at most 50;
* ``notes`` are joined with a separator (identical notes once), at most 2000 characters;
* opt-in is NEVER touched: consent is not inherited, not even for the same phone number;
* credit days and every source-owned field stay as the survivor has them.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

from app.parties.schemas import MAX_MERGE_IDS, MAX_NOTES, MAX_TAGS

NOTES_SEPARATOR = "\n---\n"


class MergePlanError(ValueError):
    """The merge request itself is wrong (the API has already refused these as a 422)."""


@dataclass(frozen=True, repr=False)  # repr=False: notes are free text
class PartyFacts:
    id: uuid.UUID
    do_not_remind: bool
    tags: tuple[str, ...]
    notes: str | None


@dataclass(frozen=True, repr=False)
class MergePlan:
    survivor_id: uuid.UUID
    merged_ids: tuple[uuid.UUID, ...]  # ascending: the order the rows are locked in
    changes: dict[str, object] = field(default_factory=dict)  # survivor columns that change


def _joined_notes(parts: Sequence[str | None]) -> str | None:
    kept: list[str] = []
    for part in parts:
        if part is not None and part.strip() and part not in kept:
            kept.append(part)
    if not kept:
        return None
    return NOTES_SEPARATOR.join(kept)[:MAX_NOTES]


def plan_merge(survivor: PartyFacts, others: Sequence[PartyFacts]) -> MergePlan:
    if not 1 <= len(others) <= MAX_MERGE_IDS:
        raise MergePlanError("a merge needs 1 to 50 other parties")
    ids = [party.id for party in others]
    if len(set(ids)) != len(ids) or survivor.id in ids:
        raise MergePlanError("a party may appear only once in a merge")
    ordered = sorted(others, key=lambda party: party.id)

    changes: dict[str, object] = {}
    if any(party.do_not_remind for party in ordered) and not survivor.do_not_remind:
        changes["do_not_remind"] = True

    tags: dict[str, None] = dict.fromkeys(survivor.tags)
    for party in ordered:
        for tag in party.tags:
            tags.setdefault(tag, None)
    union = list(tags)[:MAX_TAGS]
    if union != list(survivor.tags):
        changes["tags"] = union

    notes = _joined_notes([survivor.notes, *(party.notes for party in ordered)])
    current = survivor.notes if survivor.notes is not None and survivor.notes.strip() else None
    if notes != current:
        changes["notes"] = notes
    return MergePlan(survivor.id, tuple(party.id for party in ordered), changes)
