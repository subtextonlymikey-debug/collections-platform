"""Large LOCAL data set for checking that queries use the documented indexes:

    python -m app.seed_bulk                 # 100,000 invoices
    python -m app.seed_bulk --invoices 250000

Everything is generated inside PostgreSQL (generate_series), so 100,000 invoices take seconds.
Refuses to run unless ENVIRONMENT=local. Safe to run twice (deterministic ids, ON CONFLICT DO
NOTHING). Runs as the RUNTIME role through tenant_session(), like the normal seed.

After loading, run ANALYZE as the owner so the planner has statistics (the tests do):
    docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c ANALYZE'
Synthetic data only: example.com e-mail is not used, phone numbers are +91 9000 1xxxxx.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import uuid

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.config import get_settings
from app.db import get_engine, system_session, tenant_session

_NAMESPACE = uuid.UUID("b01cb01c-0000-4000-8000-000000b01c00")
DEFAULT_INVOICES = 100_000
INVOICES_PER_PARTY = 5


def tenant_uuid(slug: str) -> uuid.UUID:
    return uuid.uuid5(_NAMESPACE, f"tenant/{slug}")


def data_source_uuid(slug: str) -> uuid.UUID:
    return uuid.uuid5(_NAMESPACE, f"data_source/{slug}")


def party_uuid(slug: str, number: int) -> uuid.UUID:
    """Same value the SQL below computes: md5(slug || 'party' || n) read as a UUID."""
    return uuid.UUID(hashlib.md5(f"{slug}party{number}".encode()).hexdigest())  # noqa: S324


_PARTIES_SQL = """
INSERT INTO parties (id, tenant_id, data_source_id, source_id, name, phone_e164,
                     credit_days, language, tags)
SELECT CAST(md5(CAST(:slug AS text) || 'party' || g) AS uuid),
       CAST(:tenant AS uuid), CAST(:source AS uuid),
       'LEDGER-' || g,
       'Party ' || g || ' ' || (ARRAY['Traders', 'Enterprises', 'Agencies', 'Stores'])[1 + g % 4],
       CASE WHEN g % 7 = 3 THEN NULL ELSE '+9190001' || lpad(g::text, 5, '0') END,
       (ARRAY[15, 30, 45, 60])[1 + g % 4],
       (ARRAY['en', 'hi', 'mr'])[1 + g % 3],
       ARRAY['bulk']
FROM generate_series(1, :parties) AS g
ON CONFLICT DO NOTHING
"""

# Due dates spread over +/- 1 year; ~60% of invoices unpaid (open/partial), 10% disputed.
_INVOICES_SQL = """
INSERT INTO invoices (id, tenant_id, party_id, data_source_id, source_id, invoice_number,
                      invoice_date, due_date, original_amount, pending_amount, status)
SELECT CAST(md5(CAST(:slug AS text) || 'invoice' || g) AS uuid), CAST(:tenant AS uuid),
       CAST(md5(CAST(:slug AS text) || 'party' || (1 + g % :parties)) AS uuid),
       CAST(:source AS uuid),
       'INV-' || g, 'INV/' || g, due - 30, due, amount,
       CASE status WHEN 'paid' THEN 0 WHEN 'partial' THEN round(amount * 0.6, 2) ELSE amount END,
       status
FROM (
    SELECT g,
           current_date + ((g * 13) % 730 - 365) AS due,
           CAST(1000 + (g * 37) % 90000 AS numeric(14, 2)) AS amount,
           (ARRAY['paid', 'paid', 'paid', 'partial', 'disputed',
                  'open', 'open', 'open', 'open', 'open'])[1 + (g / 3) % 10] AS status
    FROM generate_series(1, :invoices) AS g
) AS generated
ON CONFLICT DO NOTHING
"""


def seed_bulk(
    engine: Engine | None = None, *, slug: str, invoices: int = DEFAULT_INVOICES
) -> uuid.UUID:
    """Create one tenant with ``invoices`` invoices and invoices/5 parties. Returns its id."""
    tenant, source = tenant_uuid(slug), data_source_uuid(slug)
    parties = max(1, invoices // INVOICES_PER_PARTY)
    with system_session(engine=engine) as session:
        session.execute(
            text("INSERT INTO tenants (id, name, slug) VALUES (:id, :name, :slug) "
                 "ON CONFLICT DO NOTHING"),
            {"id": tenant, "name": f"Bulk {slug}", "slug": slug},
        )
    with tenant_session(tenant, engine=engine) as session:
        session.execute(text("SET LOCAL statement_timeout = '600s'"))
        session.execute(
            text("INSERT INTO tenant_profile (tenant_id, legal_name, display_name) "
                 "VALUES (:tenant, :name, :name) ON CONFLICT DO NOTHING"),
            {"tenant": tenant, "name": f"Bulk {slug}"},
        )
        session.execute(
            text("INSERT INTO tenant_settings (tenant_id) VALUES (:tenant) ON CONFLICT DO NOTHING"),
            {"tenant": tenant},
        )
        session.execute(
            text("INSERT INTO data_sources (id, tenant_id, kind, name) "
                 "VALUES (:id, :tenant, 'manual', 'Bulk') ON CONFLICT DO NOTHING"),
            {"id": source, "tenant": tenant},
        )
        params = {"slug": slug, "tenant": str(tenant), "source": str(source)}
        session.execute(text(_PARTIES_SQL), {**params, "parties": parties})
        session.execute(text(_INVOICES_SQL), {**params, "parties": parties, "invoices": invoices})
    return tenant


def main(argv: list[str] | None = None, environment: str | None = None) -> int:
    parser = argparse.ArgumentParser(description="Load a large local data set.")
    parser.add_argument("--invoices", type=int, default=DEFAULT_INVOICES)
    args = parser.parse_args(argv)
    env = environment or get_settings().environment
    if env != "local":
        print(f"Refusing to seed: ENVIRONMENT is {env!r} (local only).", file=sys.stderr)
        return 1
    seed_bulk(get_engine(), slug="bulk-large", invoices=args.invoices)
    seed_bulk(get_engine(), slug="bulk-small", invoices=max(1000, args.invoices // 20))
    print(f"Loaded {args.invoices} invoices (tenant bulk-large) plus a small second tenant.")
    print("Run ANALYZE as the owner role so the planner has statistics.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
