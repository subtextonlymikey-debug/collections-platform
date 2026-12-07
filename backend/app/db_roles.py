"""Creates / refreshes the login role the application uses at runtime.

Called by migrations/env.py after ``alembic upgrade``. Idempotent: running it again only
re-applies the password (so rotating the password in APP_DATABASE_URL works).

The group role ``app_runtime`` (created by migration 0006) holds all privileges. The login role
named in APP_DATABASE_URL is just a member of it: NOSUPERUSER, NOBYPASSRLS, no CREATEDB/CREATEROLE.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine.url import make_url

GROUP_ROLE = "app_runtime"
_ATTRIBUTES = "LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"


def provision_app_login_role(connection: Connection, app_database_url: str) -> bool:
    """Create or update the runtime login role. Returns False if the group role is missing
    (migrations not applied yet), True otherwise."""
    url = make_url(app_database_url)
    if not url.username or not url.password:
        raise RuntimeError("APP_DATABASE_URL needs a user name and a password")

    group_exists = connection.execute(
        text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": GROUP_ROLE}
    ).first()
    if not group_exists:
        return False

    exists = connection.execute(
        text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": url.username}
    ).first()
    verb = "ALTER" if exists else "CREATE"
    # Quote the identifier and the password INSIDE PostgreSQL (%I / %L): no string building here.
    statements = connection.execute(
        text(
            "SELECT format(CAST(:create AS text), CAST(:u AS text), CAST(:p AS text)), "
            "format('GRANT %I TO %I', CAST(:g AS text), CAST(:u AS text))"
        ),
        {
            "create": f"{verb} ROLE %I WITH {_ATTRIBUTES} PASSWORD %L",
            "u": url.username,
            "p": url.password,
            "g": GROUP_ROLE,
        },
    ).one()
    # Run on the raw driver connection WITHOUT parameters, so a '%' in a password is not read as
    # a placeholder. Same transaction as the rest of the migration run.
    raw = connection.connection.driver_connection
    for statement in statements:
        raw.execute(statement)
    return True
