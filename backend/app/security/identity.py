"""The only thing P5 needs to know about "who is calling". P3's authenticated principal satisfies
this Protocol in the wiring step; tests use a small fake. P5 never imports P3 code."""

from __future__ import annotations

import uuid
from typing import Protocol


class Identity(Protocol):
    @property
    def tenant_id(self) -> uuid.UUID: ...

    @property
    def user_id(self) -> uuid.UUID | None:
        """None for an API-key caller (there is no user)."""
        ...
