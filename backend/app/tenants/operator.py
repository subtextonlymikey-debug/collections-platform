"""Operator commands: create, suspend and activate a tenant (workspace).

These run from ``app.cli`` with the OWNER database role (inside the one-shot ``migrate``
container), never inside the ``api`` container, so the API never holds owner credentials.
Each command is ONE transaction: it either does everything or nothing, and it leaves a
security event. Nothing here prints or logs a password.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import insert, select, text, update
from sqlalchemy.exc import IntegrityError

from app.auth.errors import Conflict, NotFound
from app.auth.models import USERS
from app.auth.service import AuthService, record_event
from app.db import tenant_session
from app.models import Tenant, TenantProfile, TenantSettings, User
from app.tenants.validation import validate_email, validate_name, validate_slug

Status = Literal["active", "suspended"]


def create_tenant(
    service: AuthService, *, slug: str, name: str, owner_email: str, owner_name: str, password: str
) -> uuid.UUID:
    """The tenant, its company profile, its settings (defaults) and its first owner."""
    slug = validate_slug(slug)
    name = validate_name(name, "name")
    owner_name = validate_name(owner_name, "owner_name")
    owner_email = validate_email(owner_email, "owner_email")
    service.check_new_password(password, owner_email)
    password_hash = service.passwords.hash(password)  # before the transaction: it is slow
    tenant_id = uuid.uuid4()
    try:
        with tenant_session(tenant_id, engine=service.engine) as session:
            session.add(Tenant(id=tenant_id, name=name, slug=slug))
            session.flush()
            session.execute(
                insert(TenantProfile).values(
                    tenant_id=tenant_id, legal_name=name, display_name=name
                )
            )
            session.execute(insert(TenantSettings).values(tenant_id=tenant_id))
            user = User(
                tenant_id=tenant_id, name=owner_name, email=owner_email.strip(), role="owner",
                password_hash=password_hash,
            )  # fmt: skip
            session.add(user)
            session.flush()
            session.execute(
                update(USERS)
                .where(USERS.c.id == user.id)
                .values(password_changed_at=datetime.now(UTC))
            )
            record_event(
                session, tenant_id=tenant_id, action="tenant.created", entity="tenant",
                entity_id=tenant_id, after={"slug": slug, "name": name},
            )  # fmt: skip
            record_event(
                session, tenant_id=tenant_id, user_id=user.id, action="user.owner_created",
                entity="user", entity_id=user.id, after={"role": "owner", "email": user.email},
            )  # fmt: skip
    except IntegrityError:
        raise Conflict(
            "The workspace code or the owner e-mail is invalid or already used", code="tenant_taken"
        ) from None
    return tenant_id


def set_status(service: AuthService, *, slug: str, status: Status) -> bool:
    """Suspend or activate a tenant. Returns False when it already had that status.

    A suspended tenant's users and API keys are refused on their very next request, and no one
    can log in or refresh (the authentication code checks ``tenants.status`` every time).
    """
    with service.engine.connect() as connection:
        tenant_id = connection.execute(
            text("SELECT id FROM tenants WHERE slug = :slug"), {"slug": slug}
        ).scalar_one_or_none()
    if tenant_id is None:
        raise NotFound("Workspace not found")
    with tenant_session(tenant_id, engine=service.engine) as session:
        current = session.execute(select(Tenant.status).where(Tenant.id == tenant_id)).scalar_one()
        if current == status:
            return False
        session.execute(
            update(Tenant)
            .where(Tenant.id == tenant_id)
            .values(status=status)
            .execution_options(synchronize_session=False)
        )
        record_event(
            session, tenant_id=tenant_id,
            action="tenant.suspended" if status == "suspended" else "tenant.activated",
            entity="tenant", entity_id=tenant_id, before={"status": current},
            after={"status": status},
        )  # fmt: skip
    return True
