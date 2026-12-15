#!/usr/bin/env bash
# P7 demo, from a fresh clone. Save the proof:  bash scripts/p7_demo.sh 2>&1 | tee p7_demo.log
# Uses its own compose project (p7demo) and deletes only that project's volumes.
# Ports 5432 and 8000 must be free: stop the development stack first. Needs only Docker.
# The tenants are created with the OPERATOR tool (the migrate container, which holds the owner
# database role); passwords are random and never printed. Alembic always runs in the migrate
# service, never in the api container.
set -Eeuo pipefail
cd "$(dirname "$0")/.."
export COMPOSE_PROJECT_NAME=p7demo
[ -f .env ] || cp .env.example .env

suffix="$(date +%s)${RANDOM}"
export A_WS="p7a-${suffix}" B_WS="p7b-${suffix}"
export A_EMAIL="owner@${A_WS}.invalid" B_EMAIL="owner@${B_WS}.invalid"
export A_PW="Demo-Owner-${suffix}-Aa1" B_PW="Demo-Owner-${suffix}-Bb2"

step() { printf '\n=== %s ===\n' "$1"; }
operator() { docker compose run --rm -T migrate python -m app.cli "$@"; }
cleanup() { docker compose down -v >/dev/null 2>&1 || true; }
trap cleanup EXIT
cleanup

demo() {
  STAGE="$1" docker compose exec -T \
    -e STAGE -e A_WS -e A_EMAIL -e A_PW -e B_WS -e B_EMAIL -e B_PW \
    api python - < scripts/p7_demo.py
}
ingest() { # reads JSON Lines on stdin
  docker compose exec -T api python -m app.cli ingest-file --tenant "$A_WS" \
    --data-source "$source_id" --file -
}

step "Build, start PostgreSQL, migrate, start the API"
docker compose build migrate api
docker compose up -d --wait postgres
docker compose run --rm -T migrate alembic upgrade head
docker compose run --rm -T migrate alembic check
docker compose up -d --wait api
docker compose ps

step "Two throw-away tenants (A has the data, B is the stranger)"
printf '%s\n' "$A_PW" | operator create-tenant --slug "$A_WS" --name "P7 Demo A" \
  --owner-email "$A_EMAIL" --password-stdin
printf '%s\n' "$B_PW" | operator create-tenant --slug "$B_WS" --name "P7 Demo B" \
  --owner-email "$B_EMAIL" --password-stdin
source_id="$(docker compose exec -T -e A_WS api python -c '
import os
from sqlalchemy import insert, select
from app.db import system_session, tenant_session
from app.models import DataSource, Tenant
with system_session() as s:
    tenant = s.execute(select(Tenant.id).where(Tenant.slug == os.environ["A_WS"])).scalar_one()
with tenant_session(tenant) as s:
    row = insert(DataSource).values(tenant_id=tenant, kind="csv", name="Demo CSV")
    print(s.execute(row.returning(DataSource.id)).scalar_one())
' | tail -n 1 | tr -d '\r')"
echo "external data source: ${source_id}"

step "Stage 1: roles, a manual party, consent cannot be forged"
demo 1

step "Import 1: an imported customer, two duplicates and an open invoice (CSV-style source)"
ingest <<'JSONL'
{"type": "party", "source_id": "P1", "name": "Imported Traders", "phone": "9000000001", "credit_days": 30}
{"type": "party", "source_id": "P3", "name": "Dup Survivor", "phone": "9000000003"}
{"type": "party", "source_id": "P4", "name": "Dup Twin", "phone": "9000000003"}
{"type": "invoice", "source_id": "I1", "party_source_id": "P4", "invoice_number": "INV-1", "invoice_date": "2026-11-01", "due_date": "2026-12-01", "original_amount": "100.00", "pending_amount": "100.00", "status": "open"}
JSONL

step "Stage 2: source-owned fields, platform-owned edits, consent with evidence, ETags, roles, isolation, merge"
demo 2

step "Import 2: the source renames and re-numbers P1, resends the merged party and a NEW invoice for it"
ingest <<'JSONL'
{"type": "party", "source_id": "P1", "name": "Imported Traders Renamed", "phone": "9000000009", "credit_days": 30}
{"type": "party", "source_id": "P3", "name": "Dup Survivor", "phone": "9000000003"}
{"type": "party", "source_id": "P4", "name": "Dup Twin", "phone": "9000000003"}
{"type": "invoice", "source_id": "I1", "party_source_id": "P4", "invoice_number": "INV-1", "invoice_date": "2026-11-01", "due_date": "2026-12-01", "original_amount": "100.00", "pending_amount": "100.00", "status": "open"}
{"type": "invoice", "source_id": "I2", "party_source_id": "P4", "invoice_number": "INV-2", "invoice_date": "2026-11-05", "due_date": "2026-12-05", "original_amount": "50.00", "pending_amount": "50.00", "status": "open"}
JSONL

step "Stage 3: platform edits survived, the phone change ended the consent, the import landed on the survivor"
demo 3

step "alembic upgrade head and alembic check (migrate service)"
docker compose run --rm -T migrate alembic upgrade head
docker compose run --rm -T migrate alembic check
