# P4: what is built, what is blocked, and questions

Branch `feature/p4-tenants` is stacked on `feature/p2-database` because P3 is still in progress.
Nothing below depends on a guess about P3's code.

## Built and tested without P3
* Validators, limits, contact-window helper, models, migration 0011 (+ backfill), docs.
* `payloads.py` (request parsing, unknown-field rejection, GSTIN/state rule, ETag, `?at=`).
* `service.py` (all database operations, version checks, 404-by-RLS, before/after for events).
* Seed fix: `tenant_session(tenant_id, engine=engine)` inside `_seed_tenant`, with the profile and
  settings inserts inside it.

## Waits for P3 (unchanged names from the P3 review, not yet verifiable)
1. **Routes**: `GET /tenant`, `GET/PUT /company`, `PUT/GET/DELETE /company/logo`,
   `GET/PUT /settings`, `GET/POST/DELETE /holidays`, `GET /settings/contact-window/check`, with
   `Depends(require("settings:read" | "settings:manage"))`, `PreconditionFailed` (412) and
   `PreconditionRequired` (428) beside `app.auth.errors`, ETag / `Cache-Control: no-store` /
   logo headers (`nosniff`, `inline`).
2. `record_event(...)` call after every change (`Change.before/after`; skip when `changed` is False).
3. Role-by-endpoint tests, unauthenticated tests; suspension tests (token, login, refresh, API key).
4. Operator CLI (`create-tenant`, `suspend-tenant`, `activate-tenant`) on the OWNER URL.
5. Log-capture test, `scripts/p4_demo.sh`, docs for endpoints / status / the tool.
6. Rebase onto P3's tip; renumber the migration to `0011_tenant_config`, `down_revision =
   "0010_auth_rls_functions"` (file + `revision` + the tests that mention `0009`/`0008`: the
   backfill and round-trip tests in `tests/db/test_db_tenant_config.py` target `0008_tenants_rls`
   and must target P3's head instead).

## Decisions recorded (from the product owner's answers)
Q3 keep `tenants.timezone`/`send_window_*`, mark deprecated, drop later. Q4 address optional. Q5
reject a state/GSTIN mismatch (done). Q6, Q7 as built. Q8 raise the PostgreSQL minimum to 15
(matrix 15, 16, 18) in a SEPARATE small PR. Q9 operator tool uses the owner URL.

## Questions still open
1. What status does P3 give a malformed `If-Match` (400 or 422)? Built: `parse_if_match` raises
   `ValidationFailure("If-Match", ...)`; the route maps it to whatever P3's validation error is.
2. Should `DELETE /company/logo` require `If-Match`? The brief only says PUT. Built: no.
3. `PUT /company/logo`: raw body with `Content-Type`, or multipart? Built for raw bytes plus the
   declared `Content-Type` (`service.set_logo(data=..., declared_type=...)` works for either).
4. Reading a tenant's own `tenants` row is not restricted by the database. Built: the service
   always filters by the caller's tenant id.
