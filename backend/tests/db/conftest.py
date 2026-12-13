"""Fixtures for tests that need a real PostgreSQL.

CI always provides one and sets REQUIRE_DB=1, so these tests FAIL (never skip) when it is
missing. Locally they are skipped when no database is reachable.

Each test session creates a throw-away database, runs the real Alembic migrations in it, and
drops it afterwards. The owner URL must be a role that may CREATE DATABASE and CREATE ROLE
(the postgres superuser in CI and in docker compose).
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import cached_property
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, insert, text
from sqlalchemy.engine import Engine, make_url

from app.config import Settings
from app.db import build_engine, system_session, tenant_session
from app.models import (
    AuditLog,
    DataSource,
    Invoice,
    Party,
    Payment,
    SyncRun,
    Tenant,
    TenantHoliday,
    TenantProfile,
    TenantSettings,
    User,
)

BACKEND_DIR = Path(__file__).resolve().parents[2]

# Captured at import time: the autouse fixture in tests/conftest.py removes these variables
# from the environment before every test.
_OWNER_URL = os.environ["DATABASE_URL"]
_APP_URL = os.environ["APP_DATABASE_URL"]


def _settings() -> Settings:
    return Settings(
        environment="local",
        app_domain="localhost",
        database_url="postgresql+psycopg://owner:pw@localhost/x",
        app_database_url="postgresql+psycopg://runtime:pw@localhost/x",
        secret_key="t" * 40,
    )


@dataclass
class Database:
    name: str
    owner_url: str
    app_url: str
    _engines: list[Engine] = field(default_factory=list)

    @cached_property
    def owner_engine(self) -> Engine:
        engine = build_engine(self.owner_url, _settings())
        self._engines.append(engine)
        return engine

    @cached_property
    def app_engine(self) -> Engine:
        """Engine for the RUNTIME role: what the application uses (RLS applies)."""
        engine = build_engine(self.app_url, _settings())
        self._engines.append(engine)
        return engine

    def alembic_config(self) -> Config:
        cfg = Config(str(BACKEND_DIR / "alembic.ini"))
        cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
        cfg.attributes["owner_url"] = self.owner_url
        cfg.attributes["app_url"] = self.app_url
        # Fixed value: the migration must not depend on which environment variables a test left set
        # (env.py otherwise loads the full application settings, which a test may have cleared).
        cfg.attributes["lock_timeout_ms"] = 5000
        return cfg

    def migrate(self) -> None:
        command.upgrade(self.alembic_config(), "head")

    def dispose(self) -> None:
        for engine in self._engines:
            engine.dispose()
        self._engines.clear()


def _create_database(migrate: bool) -> Database:
    name = f"p2_{uuid.uuid4().hex[:12]}"
    admin = create_engine(_OWNER_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    admin.dispose()
    database = Database(
        name=name,
        owner_url=make_url(_OWNER_URL).set(database=name).render_as_string(hide_password=False),
        app_url=make_url(_APP_URL).set(database=name).render_as_string(hide_password=False),
    )
    if migrate:
        database.migrate()
    return database


def _drop_database(database: Database) -> None:
    database.dispose()
    admin = create_engine(_OWNER_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{database.name}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture(scope="session")
def pg_server() -> None:
    engine = create_engine(_OWNER_URL, connect_args={"connect_timeout": 3})
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as error:
        if os.environ.get("REQUIRE_DB") == "1":
            raise
        pytest.skip(f"PostgreSQL is not reachable ({type(error).__name__}); skipping")
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def migrated_db(pg_server) -> Database:
    """One fully migrated database shared by the tests that only add their own tenants."""
    database = _create_database(migrate=True)
    yield database
    _drop_database(database)


@pytest.fixture(scope="module")
def migrated_module_db(pg_server) -> Database:
    """A fully migrated database private to one test module (for expensive data sets)."""
    database = _create_database(migrate=True)
    yield database
    _drop_database(database)


@pytest.fixture
def make_database(pg_server):
    """Factory for a fresh, isolated database (for tests that migrate or seed)."""
    created: list[Database] = []

    def _make(migrate: bool = True) -> Database:
        database = _create_database(migrate)
        created.append(database)
        return database

    yield _make
    for database in created:
        _drop_database(database)


@dataclass
class TenantData:
    id: uuid.UUID
    slug: str
    user_id: uuid.UUID = field(default_factory=uuid.uuid4)
    source_id: uuid.UUID = field(default_factory=uuid.uuid4)
    party_id: uuid.UUID = field(default_factory=uuid.uuid4)
    invoice_id: uuid.UUID = field(default_factory=uuid.uuid4)
    payment_id: uuid.UUID = field(default_factory=uuid.uuid4)
    sync_run_id: uuid.UUID = field(default_factory=uuid.uuid4)
    audit_id: uuid.UUID = field(default_factory=uuid.uuid4)


def create_tenant(database: Database, slug: str | None = None) -> TenantData:
    """A tenant with one row in every tenant table (invoice and payment are both 100.00)."""
    slug = slug or f"t-{uuid.uuid4().hex[:10]}"
    t = TenantData(id=uuid.uuid4(), slug=slug)
    engine = database.app_engine
    with system_session(engine=engine) as session:
        session.execute(insert(Tenant).values(id=t.id, name=f"Tenant {slug}", slug=slug))
    with tenant_session(t.id, engine=engine) as session:
        session.execute(
            insert(User).values(
                id=t.user_id, tenant_id=t.id, name="Owner",
                email=f"owner@{slug}.example.com", role="owner",
            )
        )  # fmt: skip
        session.execute(
            insert(DataSource).values(id=t.source_id, tenant_id=t.id, kind="manual", name="Manual")
        )
        session.execute(
            insert(Party).values(
                id=t.party_id, tenant_id=t.id, data_source_id=t.source_id, name="Party"
            )
        )
        session.execute(
            insert(Invoice).values(
                id=t.invoice_id, tenant_id=t.id, party_id=t.party_id, data_source_id=t.source_id,
                invoice_number="INV-1", invoice_date=date(2026, 1, 1), due_date=date(2026, 2, 1),
                original_amount=Decimal("100.00"), pending_amount=Decimal("100.00"),
            )
        )  # fmt: skip
        session.execute(
            insert(Payment).values(
                id=t.payment_id, tenant_id=t.id, party_id=t.party_id, amount=Decimal("100.00"),
                method="upi", source="manual", received_at=datetime(2026, 1, 5, tzinfo=UTC),
            )
        )  # fmt: skip
        session.execute(
            insert(SyncRun).values(id=t.sync_run_id, tenant_id=t.id, data_source_id=t.source_id)
        )
        session.execute(
            insert(TenantProfile).values(
                tenant_id=t.id, legal_name=f"Tenant {slug}", display_name=f"Tenant {slug}"
            )
        )
        session.execute(insert(TenantSettings).values(tenant_id=t.id))
        session.execute(
            insert(TenantHoliday).values(
                tenant_id=t.id, holiday_date=date(2026, 10, 20), name="Diwali"
            )
        )
        session.execute(
            insert(AuditLog).values(
                id=t.audit_id, tenant_id=t.id, action="created", entity="invoice",
                entity_id=t.invoice_id,
            )
        )  # fmt: skip
    return t


@pytest.fixture
def tenant_a(migrated_db) -> TenantData:
    return create_tenant(migrated_db)


@pytest.fixture
def tenant_b(migrated_db) -> TenantData:
    return create_tenant(migrated_db)
