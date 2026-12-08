from __future__ import annotations

import uuid
from dataclasses import dataclass


@dataclass(frozen=True)
class UserPrincipal:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: str
    session_id: uuid.UUID
    permissions: frozenset[str]
    must_change_password: bool = False
    name: str = ""
    email: str = ""


@dataclass(frozen=True)
class ApiKeyPrincipal:
    key_id: uuid.UUID
    tenant_id: uuid.UUID
    label: str
    scopes: frozenset[str]
    data_source_id: uuid.UUID | None

    def can_access_data_source(self, data_source_id: uuid.UUID) -> bool:
        """A key bound to a data source may only touch that source."""
        return self.data_source_id is None or self.data_source_id == data_source_id
