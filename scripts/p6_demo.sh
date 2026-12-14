#!/usr/bin/env bash
# P6 demo, from a fresh clone. Save the proof:  bash scripts/p6_demo.sh 2>&1 | tee p6_demo.log
# Uses its own compose project (p6demo) and deletes only that project's volumes.
# Port 5432 must be free: stop the development stack first.
set -euo pipefail
cd "$(dirname "$0")/.."
export COMPOSE_PROJECT_NAME=p6demo
[ -f .env ] || cp .env.example .env

api() { docker compose run --rm -T --no-deps api "$@"; }
migrate() { docker compose run --rm -T migrate "$@"; }
step() { printf '\n=== %s ===\n' "$1"; }
cleanup() { docker compose down -v >/dev/null 2>&1 || true; }
trap cleanup EXIT
cleanup

step "Build, start PostgreSQL, migrate"
docker compose build migrate api
docker compose up -d --wait postgres
migrate alembic upgrade head
migrate alembic check

step "Demo tenant and data source"
password="$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
printf '%s\n' "$password" | migrate python -m app.cli create-tenant --slug p6demo \
  --name "P6 Demo" --owner-email owner@example.com --password-stdin
source_id="$(api python -c '
from sqlalchemy import insert, select
from app.db import system_session, tenant_session
from app.models import DataSource, Tenant
with system_session() as s:
    tenant = s.execute(select(Tenant.id).where(Tenant.slug == "p6demo")).scalar_one()
with tenant_session(tenant) as s:
    row = insert(DataSource).values(tenant_id=tenant, kind="csv", name="Demo")
    print(s.execute(row.returning(DataSource.id)).scalar_one())
' | tail -n 1 | tr -d '\r')"

ingest() {
  api python -m app.cli ingest-file --tenant p6demo --data-source "$source_id" "$@"
}

step "1. Sample file: created"
ingest --file samples/p6_sample.jsonl
step "2. Same file again: unchanged"
ingest --file samples/p6_sample.jsonl
step "3. One record changed: updated"
ingest --file samples/p6_sample_changed.jsonl
step "4. File with bad records: report and non-zero exit"
if ingest --file samples/p6_sample_bad.jsonl; then
  echo "FAIL: bad file exited 0" >&2
  exit 1
fi
step "5. Snapshot without the credit note: one record flagged missing"
ingest --file samples/p6_sample_snapshot.jsonl --snapshot

step "6. 20,000 invoices (four batches of 5,000)"
api sh -c '
set -eu
python - <<PY
import json
for part in range(4):
    with open(f"/tmp/load{part}.jsonl", "w") as out:
        for i in range(part * 5000, (part + 1) * 5000):
            print(json.dumps({"type": "invoice", "source_id": f"LOAD-{i:05d}",
                "party_source_id": "DEMO-P1", "invoice_number": f"L/{i}",
                "invoice_date": "2026-11-01", "due_date": "2026-12-01",
                "original_amount": "100.00", "pending_amount": "100.00",
                "status": "open"}), file=out)
PY
start=$(date +%s)
for part in 0 1 2 3; do
  python -m app.cli ingest-file --tenant p6demo --data-source "$1" --file /tmp/load$part.jsonl \
    > /tmp/report.json
  grep -E "\"(created|rejected)\"" /tmp/report.json
done
echo "20,000 invoices in $(($(date +%s) - start)) seconds"
' load "$source_id"

step "7. Migrations still clean"
migrate alembic upgrade head
migrate alembic check
echo "P6 demo finished"
