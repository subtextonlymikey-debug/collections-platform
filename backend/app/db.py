"""Database plumbing: engines, declarative base, tenant-scoped sessions.

Two database roles exist (see docs/database.md):

* the OWNER role (``DATABASE_URL``) runs migrations only;
* the RUNTIME role (``APP_DATABASE_URL``) is what the application uses. It is not the owner and
  has no BYPASSRLS, so row level security always applies to it.

``get_engine()`` therefore returns an engine for the RUNTIME role. Business code gets a session
only through :func:`tenant_session` (scoped to one tenant) or :func:`system_session` (no tenant:
tenant tables return zero rows). Nothing else should create sessions.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import MetaData, create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session

from app.config import Settings, get_settings

# ONE naming convention for every constraint and index, so migrations are identical on every
# machine. Composite keys list ALL their columns (column_0_N_name). Check constraints take
# their name from the ``name=`` given in the model: CheckConstraint(..., name="status_valid")
# on table "invoices" becomes ck_invoices_status_valid. Every explicit Index gets a full name.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def build_engine(url: str, settings: Settings | None = None) -> Engine:
    """Engine with pool limits, UTC, and a statement timeout on every connection."""
    cfg = settings or get_settings()
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=cfg.db_pool_size,
        max_overflow=cfg.db_max_overflow,
        pool_timeout=cfg.db_pool_timeout_seconds,
        pool_recycle=cfg.db_pool_recycle_seconds,
        connect_args={
            "options": f"-c timezone=UTC -c statement_timeout={cfg.db_statement_timeout_ms}",
            "application_name": cfg.service_name,
        },
    )


@lru_cache
def get_engine() -> Engine:
    """Engine for the RUNTIME role (row level security applies to it)."""
    return build_engine(get_settings().app_database_url)


def check_database(engine: Engine | None = None) -> None:
    """Raise if the database cannot be reached."""
    with (engine or get_engine()).connect() as connection:
        connection.execute(text("SELECT 1"))


class TenantSession(Session):
    """Session whose every transaction starts by setting ``app.tenant_id``.

    The setting is transaction-local (``set_config(..., true)``), so it can never leak to the
    next user of a pooled connection. If code commits in the middle of the block, the next
    transaction sets it again. If it were ever missing, row level security returns zero rows
    (fail closed), never all rows.
    """


@event.listens_for(TenantSession, "after_begin")
def _apply_tenant(session, transaction, connection) -> None:
    tenant_id = session.info.get("tenant_id")
    if tenant_id is not None:
        connection.execute(
            text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
            {"tenant_id": tenant_id},
        )


@contextmanager
def tenant_session(
    tenant_id: uuid.UUID | str, *, engine: Engine | None = None
) -> Iterator[TenantSession]:
    """A session that can only see and change ONE tenant's rows. Commits on success.

    >>> with tenant_session(tenant_id) as session:
    ...     session.execute(select(Invoice))      # only this tenant's invoices
    """
    tenant = str(uuid.UUID(str(tenant_id)))  # ValueError for anything that is not a UUID
    session = TenantSession(bind=engine or get_engine(), expire_on_commit=False)
    session.info["tenant_id"] = tenant
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


@contextmanager
def system_session(*, engine: Engine | None = None) -> Iterator[Session]:
    """A session with NO tenant. Tenant tables return zero rows; ``tenants`` and
    ``webhook_events`` (which have no row level security) are reachable. For code that runs
    before a tenant is known (webhook intake, tenant lookup)."""
    session = Session(bind=engine or get_engine(), expire_on_commit=False)
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
