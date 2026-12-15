"""Duplicate candidates: parties of ONE tenant that share a phone, a GSTIN or a lower-case name.
PURE. A party can be in one group per reason. The caller passes only live (not deleted) parties.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass

REASONS = ("phone", "gstin", "name")


@dataclass(frozen=True, repr=False)  # repr=False: phone and name are personal data
class PartyKeys:
    id: uuid.UUID
    name_lower: str | None
    phone: str | None
    gstin: str | None


@dataclass(frozen=True)
class DuplicateGroup:
    reason: str
    ids: tuple[uuid.UUID, ...]  # ascending


def _key(party: PartyKeys, reason: str) -> str | None:
    value = {"phone": party.phone, "gstin": party.gstin, "name": party.name_lower}[reason]
    return value if value is not None and value.strip() else None


def group_duplicates(
    parties: Iterable[PartyKeys], reasons: Iterable[str] = REASONS
) -> list[DuplicateGroup]:
    rows = list(parties)
    groups: list[DuplicateGroup] = []
    for reason in REASONS:
        if reason not in reasons:
            continue
        by_key: dict[str, set[uuid.UUID]] = {}
        for party in rows:
            key = _key(party, reason)
            if key is not None:
                by_key.setdefault(key, set()).add(party.id)
        found = [tuple(sorted(ids)) for ids in by_key.values() if len(ids) > 1]
        groups.extend(DuplicateGroup(reason, ids) for ids in sorted(found))
    return groups
