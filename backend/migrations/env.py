"""Alembic environment.

Migrations run as the OWNER role (DATABASE_URL, which only the one-shot "migrate" service has).
After they are applied, the RUNTIME login role named in APP_DATABASE_URL is created or refreshed
(app/db_roles.py). Tests and tooling can override the URLs and the lock timeout through
``config.attributes`` ("owner_url", "app_url", "lock_timeout_ms").

Every migration runs with a ``lock_timeout``: if a lock is not available quickly, the migration
FAILS (and rolls back, DDL is transactional) instead of waiting in the lock queue, where it would
also block every query that arrives after it on the same table.
"""

from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine, pool, text

import app.models  # noqa: F401  (registers every table on Base.metadata)
from app.db import Base
from app.db_roles import provision_app_login_role

config = context.config
target_metadata = Base.metadata


def _owner_url() -> str:
    url = config.attributes.get("owner_url")
    if url:
        return url
    from app.config import get_settings

    url = get_settings().database_url
    if not url:
        raise RuntimeError(
            "DATABASE_URL (the owner/migration role) is required to run migrations. "
            "Run them through the 'migrate' service; api and worker intentionally do not have it."
        )
    return url


def _app_url() -> str:
    url = config.attributes.get("app_url")
    if url:
        return url
    from app.config import get_settings

    return get_settings().app_database_url


def _lock_timeout_ms() -> int:
    value = config.attributes.get("lock_timeout_ms")
    if value is not None:
        return int(value)
    from app.config import get_settings

    return get_settings().migration_lock_timeout_ms


def run_migrations_offline() -> None:
    context.configure(
        url=_owner_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.execute(f"SET LOCAL lock_timeout = '{_lock_timeout_ms()}ms'")
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_owner_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        # Session-level (is_local = false) so it also holds for the whole migration transaction.
        # Committed first so Alembic still starts and commits its own transaction.
        connection.execute(
            text("SELECT set_config('lock_timeout', :ms, false)"), {"ms": f"{_lock_timeout_ms()}ms"}
        )
        connection.commit()
        context.configure(
            connection=connection, target_metadata=target_metadata, compare_type=True
        )
        with context.begin_transaction():
            context.run_migrations()
        # Idempotent: creates the runtime login role, or just re-applies its password.
        provision_app_login_role(connection, _app_url())
        connection.commit()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
