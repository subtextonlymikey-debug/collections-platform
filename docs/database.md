# Database

PostgreSQL 13+ (16 in docker compose). CI runs every database test on 13, 16 and 18. SQLAlchemy 2.x models in `backend/app/models/`, Alembic
migrations in `backend/migrations/versions/`. This is the foundation every later task reads and
writes, so changes here are reviewed with extra care.

## ER diagram

Every arrow below is a **tenant-safe composite foreign key** `(tenant_id, x_id)`, except the
`tenants` links, which are plain. A row can never point at another tenant's row.

```mermaid
erDiagram
    tenants ||--o{ users : has
    tenants ||--o{ data_sources : has
    tenants ||--o{ parties : has
    tenants ||--o{ invoices : has
    tenants ||--o{ payments : has
    tenants ||--o{ audit_log : has
    tenants |o--o{ webhook_events : "resolved to"
    data_sources ||--o{ api_keys : "optional scope"
    data_sources ||--o{ parties : imported_by
    data_sources ||--o{ invoices : imported_by
    data_sources ||--o{ credit_notes : imported_by
    data_sources ||--o{ sync_runs : runs
    data_sources |o--o{ payments : "optional"
    parties ||--o{ invoices : owes
    parties ||--o{ payments : pays
    parties ||--o{ credit_notes : receives
    invoices |o--o{ credit_notes : "optional"
    payments ||--o{ payment_allocations : split_into
    invoices ||--o{ payment_allocations : settled_by
    users |o--o{ payments : created_by
    users |o--o{ audit_log : actor

    tenants {
        uuid id PK
        text slug UK
        text status
        text timezone
    }
    users {
        uuid id PK
        uuid tenant_id FK
        text email "unique per tenant, case-insensitive"
        text role
    }
    data_sources {
        uuid id PK
        uuid tenant_id FK
        text kind
        jsonb config "no secrets"
    }
    api_keys {
        uuid id PK
        text key_prefix UK
        text key_hash "never the key"
    }
    parties {
        uuid id PK
        text source_id "unique per data source"
        text phone_e164
        bool whatsapp_opt_in
    }
    invoices {
        uuid id PK
        text source_id "unique per data source"
        numeric original_amount
        numeric pending_amount
        text status
    }
    payments {
        uuid id PK
        numeric amount
        text method
        text source
    }
    payment_allocations {
        uuid id PK
        numeric amount "sum per payment <= payment.amount"
    }
    credit_notes {
        uuid id PK
        numeric amount
    }
    sync_runs {
        uuid id PK
        timestamptz started_at
        text status
    }
    webhook_events {
        uuid id PK
        text source
        text event_id "unique with source"
    }
    audit_log {
        uuid id PK
        text action
        jsonb before
        jsonb after
    }
```

## Conventions

1. **Primary keys** are UUID, default `gen_random_uuid()` (set in the database; the ORM also fills it).
2. **`created_at` / `updated_at`**: `timestamptz`, UTC. `updated_at` is refreshed by a **database
   trigger** (`set_updated_at()`), so raw SQL and bulk updates are covered, not only the ORM.
   `audit_log` is append-only and has `created_at` only. Connections are opened with `timezone=UTC`.
3. **`tenant_id UUID NOT NULL`** with a foreign key to `tenants` on every business table
   (`webhook_events.tenant_id` is nullable until the event is matched to a tenant).
4. **Money** is `NUMERIC(14,2)`, always `Decimal` in code. The `Money` column type
   (`app/models/types.py`) refuses `float`, `bool`, and values with more than 2 decimals instead
   of letting PostgreSQL round silently. `currency` defaults to `'INR'`.
5. **Status/type fields** are `text` + a named `CHECK`. No PostgreSQL ENUM types.
6. **Financial data is never hard-deleted.** Soft delete with `deleted_at` where deletion is
   needed. The application role has no `DELETE` privilege on parties, invoices, payments,
   allocations or credit notes, and only `SELECT, INSERT` on `audit_log`.
7. **Names** come from one naming convention on `Base.metadata` (`app/db.py`):
   `pk_<table>`, `uq_<table>_<cols>`, `fk_<table>_<cols>_<referred>`,
   `ck_<table>_<name>`, `ix_<table>_<cols>`. Every index has an explicit full name.
8. **Phone numbers** are E.164, enforced by `CHECK (phone_e164 ~ '^\+[1-9][0-9]{7,14}$')`.
9. **Indexes on tenant tables start with `tenant_id`.** A test enforces it. Only
   `api_keys.key_prefix` is global, on purpose (a key must be found before the tenant is known).

Two extras beyond the brief, both to stop cross-tenant mistakes:

* **Composite foreign keys.** Foreign key checks run outside row level security, so a plain
  `party_id` could point at another tenant's party. Every parent has `UNIQUE (tenant_id, id)` and
  every child references `(tenant_id, parent_id)`.
* **Opt-in evidence.** `whatsapp_opt_in = true` requires `opt_in_at` and `opt_in_source`.

## Tables

| Table | Purpose / important columns |
|---|---|
| `tenants` | One customer business. `slug` unique; `status` active/suspended; `timezone` default Asia/Kolkata; `send_window_start/end` (local time, start < end) bound when reminders may be sent. No RLS (see Decisions). |
| `users` | Staff of a tenant. `role` owner/accountant/staff/viewer. `password_hash` nullable (auth is P3). Unique `(tenant_id, lower(email))`. **Login-by-email uniqueness across tenants is decided in P3**: today the same e-mail may exist in two tenants. |
| `data_sources` | Where data comes from (`kind`: tally, csv, google_sheets, zoho_books, desktop_export, email_pdf, whatsapp_entry, api, manual). `config` jsonb: **never secrets** (a CHECK rejects keys like `password`, `token`, `api_key`). Agent health: `last_heartbeat_at`, `agent_version`, `agent_status`. |
| `api_keys` | `key_prefix` (global unique, for lookup) + `key_hash`. The key itself is never stored. `scopes` text[], `revoked_at`. |
| `parties` | Customers/debtors. `source_id` = id in the source system; unique `(tenant_id, data_source_id, source_id)` where `source_id IS NOT NULL`. `phone_e164`, `language` en/hi/mr, `whatsapp_opt_in` (+ evidence: `opt_in_source` from a fixed list, `opt_in_at`, and from P7 `opt_in_phone`, the number the consent was given for), `do_not_remind`, `tags`, `deleted_at`, `version` (P7: ETag, bumped by `trg_parties_bump_version` on every update), `merged_into_id` (P7: survivor of a merge; only on a soft-deleted row). See [parties.md](parties.md). |
| `invoices` | `original_amount`, `pending_amount` (`0 <= pending <= original`), `status` open/partial/paid/disputed/written_off/cancelled, `promise_to_pay_date`, `source_hash` (change detection on sync), same unique `source_id` rule. |
| `payments` | Money received. `amount > 0`, `method` upi/bank/cash/cheque/other, `source` razorpay/manual/import/tally_sync, `external_id` (unique per tenant+source when set, so a gateway retry is one payment), `received_at`. |
| `payment_allocations` | Part of a payment applied to an invoice. Unique `(payment, invoice)`. **Total per payment can never exceed the payment** (see below). |
| `credit_notes` | Reduces what a party owes; optional `invoice_id`; same source rules as invoices. |
| `sync_runs` | One row per sync attempt: counts, status, error. |
| `webhook_events` | Raw inbound webhooks. Unique `(source, event_id)`: the same webhook twice is never processed twice. |
| `audit_log` | Append-only trail: `action`, `entity`, `entity_id`, `before`/`after` jsonb, `ip`, `request_id`. |

### Allocation rule
Enforced twice. `app/ledger_guard.py: allocate_to_invoice()` locks the payment row
(`FOR NO KEY UPDATE`), sums, and raises `AllocationExceedsPayment`. A deferred constraint trigger
in the database repeats the check at COMMIT with the same lock, so raw SQL and two concurrent
transactions cannot get past it. Lowering a payment below its allocations is rejected as well.
Tests: `tests/db/test_db_allocations.py`.

## Tenant isolation

* The **owner role** (`DATABASE_URL`) runs migrations only. The **runtime role**
  (`APP_DATABASE_URL`) is what the API and worker use: not the owner, no `BYPASSRLS`,
  no `CREATEROLE`/`CREATEDB`. Settings refuse to start if both URLs use the same user.
* All tenant tables have RLS **enabled and forced** with one policy:
  `tenant_id = app_current_tenant()`, where that function reads the transaction-local setting
  `app.tenant_id`. No tenant set means `NULL` means **zero rows**, never all rows.
* Application code gets a session only from `app/db.py`:
  `tenant_session(tenant_id)` (sets the tenant for every transaction in the block, including after
  a mid-block `commit()`) or `system_session()` (no tenant; tenant tables return nothing).
* Roles are cluster-wide. `alembic upgrade` creates the group role `app_runtime` (migration
  0006) and then creates/refreshes the login role from `APP_DATABASE_URL` (`app/db_roles.py`).
  Downgrades never drop roles.

### Decisions for you to confirm
1. **`webhook_events` has no RLS** (its tenant is unknown until resolved). Protection is by
   grants: the runtime role can only insert and read it, updating just `tenant_id`,
   `processed_at`, `error`. **`tenants` has RLS since migration 0008**: SELECT and INSERT are
   open (login lookup and sign-up happen before a tenant exists), but UPDATE only works on the
   row where `id = app_current_tenant()`, and there is no DELETE. Code running for tenant A
   cannot edit tenant B's row (tested). Remaining consequence: the tenant list (name, slug, plan)
   is readable by the runtime role; narrowing SELECT is a P3 decision.
2. **Pre-auth lookups.** Login (by e-mail) and API-key auth must find a row before any tenant is
   known, but RLS hides it. P3 needs narrow `SECURITY DEFINER` lookup functions. Not built here.
3. **Soft-deleted rows still hold their `source_id`.** A re-import of a deleted record must revive
   the row (upsert), not insert a second one.
4. **`data_source_id` is NOT NULL** on parties, invoices, credit notes and sync runs (manual
   entry uses a `manual` data source), but nullable on payments (Razorpay payments have none).
5. **Assumed values** the brief left open: data source `status` (active/paused/error/disabled),
   `agent_status` (online/offline/error/updating), sync status (running/succeeded/failed/partial),
   tenant `plan` default `trial`, send window default 09:00 to 19:00.
6. **Extra unique rules** added: `payments (tenant, source, external_id)`,
   `payment_allocations (payment, invoice)`, `api_keys (key_prefix)`.
7. **Owner credentials live only in the one-shot `migrate` service.** It runs
   `alembic upgrade head` as the owner and exits; `api` and `worker` wait for it and only receive
   `APP_DATABASE_URL`. Tests and a CI step check that neither has `DATABASE_URL`.

## Indexes: why each exists

| Index | Serves |
|---|---|
| `invoices (tenant_id, status, due_date)` | Ageing / "what is overdue" filtered by status, ordered by due date. |
| `invoices (tenant_id, party_id)` | A party's invoices; also supports the composite foreign key. |
| `invoices (tenant_id, due_date) WHERE status IN ('open','partial')` | Reminder scheduler: small partial index over only unpaid invoices. |
| `uq_invoices_source`, `uq_parties_source`, `uq_credit_notes_source` | Import dedupe; also the target for `ON CONFLICT`. |
| `parties (tenant_id, name_lower)` | Case-insensitive name search. `name_lower` is a stored column PostgreSQL fills with `lower(name)`. Search it with `=` or `LIKE`; an index on `lower(name)` itself is not used under row level security, because `lower()` is not leakproof. |
| `parties (tenant_id, phone_e164)` | Match an incoming WhatsApp number to a party. |
| `payments (tenant_id, received_at)` | Collections reports by date range. |
| `payments (tenant_id, party_id)` | A party's payment history. |
| `uq_payments_external` | A gateway/import row delivered twice is one payment. |
| `payment_allocations (tenant_id, invoice_id)` | "Which payments settled this invoice?" (the unique `(tenant, payment, invoice)` covers the other direction). |
| `credit_notes (tenant_id, party_id)` / `(tenant_id, invoice_id)` | Credit notes per party / per invoice. |
| `sync_runs (tenant_id, data_source_id, started_at DESC)` | Latest runs of a data source. |
| `webhook_events (received_at) WHERE processed_at IS NULL` | Worker queue of unprocessed events. (No tenant prefix: tenant is unknown at intake.) |
| `audit_log (tenant_id, created_at)` | Recent activity feed. |
| `audit_log (tenant_id, entity, entity_id)` | History of one record. |
| `uq_users_tenant_lower_email`, `uq_api_keys_key_prefix` | Integrity plus the lookup path. |

## Proof that the indexes are used

`python -m app.seed_bulk` loads 100,000 invoices (plus 20,000 parties) in seconds, generated
inside PostgreSQL. `tests/db/test_db_query_plans.py` loads the same data, runs `ANALYZE`, and
`EXPLAIN`s these queries **as the runtime role under RLS**, asserting the expected index is used,
that the index *condition* contains the filtered column, and that there is no sequential scan:
unpaid invoices by overdue band (aging), disputed by status and date, the reminder batch (oldest
overdue unpaid first, uses the partial index), party by phone, party by case-insensitive name,
and the invoices of one party. Run it with `pytest tests/db/test_db_query_plans.py -v -s`.

## Migrations and locks

Every migration runs with `lock_timeout` (`MIGRATION_LOCK_TIMEOUT_MS`, default 5000). If a table
is locked by a long query, the migration fails and rolls back after that time instead of queueing
behind it and blocking every query that arrives later. Re-run it at a quieter moment. Migrations
are also tested on a database that already holds data (upgrade over seeded rows, downgrade one
step, upgrade again).

## Adding a table (checklist)

1. Model in `app/models/` using `UUIDPrimaryKeyMixin`, `TenantMixin`, `TimestampMixin`.
   Status fields: `text` + `in_list(...)`, never ENUM. Money: `Money`.
2. References to other tenant tables: composite `ForeignKeyConstraint(["tenant_id", "x_id"], ...)`
   (parent needs `UniqueConstraint("tenant_id", "id")`).
3. Migration: create the table, the `updated_at` trigger, then in the same or the next
   migration `ENABLE` + `FORCE ROW LEVEL SECURITY`, the `tenant_isolation` policy, and
   `GRANT` to `app_runtime` (no `DELETE` on financial data). Copy migration 0006.
4. Indexes start with `tenant_id`. Give every index and CHECK an explicit name.
5. `tests/db/test_db_isolation.py` picks the new table up automatically (it reads the model
   metadata) and fails if RLS is missing.

## How to create a migration

```bash
make migrate                                        # apply current migrations (one-shot "migrate" job)
# edit the models, then:
docker compose run --rm migrate alembic revision --autogenerate -m "add thing"
```
Autogenerate does **not** see triggers, policies, grants or CHECK bodies, and sometimes gets
expression indexes wrong. Read the generated file, add those by hand, then run:

```bash
docker compose run --rm migrate python scripts/check_migrations.py   # backward-compatibility rule
docker compose run --rm migrate                                      # alembic upgrade head
docker compose run --rm migrate alembic check                        # "No new upgrade operations"
docker compose run --rm migrate pytest tests/db   # needs the owner URL, so run it via migrate
```
Migrations must be backward compatible with the previous release (see CONTRIBUTING.md).

## Reset your local database

```bash
docker compose down -v          # deletes the postgres volume (ALL local data)
docker compose up -d --build    # the migrate job applies migrations, then api starts
docker compose exec api python -m app.seed
```
The seed refuses to run unless `ENVIRONMENT=local` and is safe to run twice. It creates two
demo tenants (4 users, 40 parties, 296 invoices each). Phone numbers are synthetic
(`+91 9000 0xxxxx`) but could belong to real people: **never enable WhatsApp sending against a
dev database**.
