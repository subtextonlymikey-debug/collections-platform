# Security layer (P5)

What each control does, and, just as important, what it does NOT do. The building blocks live in
`app/security/` and know nothing about P3; section 7 says how they are wired into the app.

## 1. Audit trail (`app/security/audit.py`)

`record_audit(session, identity=..., action=..., entity=..., entity_id=..., before=..., after=...,
context=...)` is called **inside the transaction that makes the change**, with the same session.
They commit together or roll back together: a failed change leaves no event, and a successful
change cannot lack one. If recording itself fails (bad data, database error) the change is rolled
back too (**fails closed**).

* Stored: tenant, user (none for an API key), action, entity, entity id, before/after, request id,
  client IP, user agent. The IP comes from `resolve_client_ip` (see 3), never from a raw header.
* **Redaction at write time:** keys such as `password`, `token`, `secret`, `key_hash`, `api_key`,
  `authorization`, `cookie` and `logo` are replaced by `[redacted]`; bytes are never stored (only
  `{"redacted": "binary", "size": n}`); a payload over 64 KB becomes a marker.
* **Limits:** append-only is enforced for the application role (no UPDATE/DELETE/TRUNCATE grant)
  but not against the database owner or a superuser. Redaction is by key name and text pattern: a
  secret under an innocent key name is **not** detected, so callers must not pass secrets.
* **The IP is personal data and is stored here on purpose** (the brief asks for it); it is the one
  place a raw IP is kept. Logs and rate-limit tables never contain raw IPs. See the open question.

### `GET /audit` (permission `audit:read`: owner and accountant)
Tenant-scoped; filters `action`, `entity`, `user`, `since`, `until` (times need an offset);
newest first; **keyset pagination** on `(created_at, id)` with an opaque `cursor` and `limit`
(1 to 200, default 50). Unknown or repeated parameters are 422. Index
`ix_audit_log_tenant_created_at_id (tenant_id, created_at DESC, id DESC)`;
`tests/db/test_db_audit_plans.py` runs `EXPLAIN` on 100,000 events and fails if it is not used.
A filter by `action`/`entity`/`user` reads the same index and filters: fine for ordinary page
sizes, not tuned for very selective filters on huge tenants.

## 2. Request protection (`request_limits.py`, `strict.py`, `install.py`)
* Body size limit (default 1 MiB, `MAX_REQUEST_BODY_BYTES`): **413**, checked on the declared
  Content-Length **and while reading**, so chunked bodies with no Content-Length and a lying
  Content-Length are cut off. The logo route has its own limit (`MAX_LOGO_REQUEST_BYTES`).
* **415** unless the content type is `application/json` (the logo route: PNG or JPEG).
* JSON nesting deeper than `MAX_JSON_DEPTH` (20) or a list longer than `MAX_JSON_LIST_LENGTH`
  (1000): **422**, found before the application parses anything.
* `StrictModel`: unknown fields rejected, strings trimmed. Use it for every request body.
* **422 never echoes input:** Pydantic's `input`, `ctx` and `url` are dropped; only `loc`, a fixed
  `msg` and the error `type` remain. (A rejected unknown field's *name* appears in `loc`.)
* Limits: none of this limits how slowly a client sends bytes or how many requests it makes
  (that is the rate limiter and the web server). Only POST, PUT and PATCH bodies are checked.

## 3. Rate limiting, PostgreSQL only (`ratelimit.py`)
* One atomic upsert per request into an **UNLOGGED** table `rate_limit_counters`
  (`ON CONFLICT (bucket_key, window_start) DO UPDATE SET hits = hits + 1 RETURNING hits`), on its
  **own short autocommit connection** (separate small pool, 1 s statement timeout), so a request
  that fails and rolls back cannot undo its count. Concurrent requests get counts 1, 2, 3 ... once
  each: the limit is never exceeded, not even by one (tested with 32 threads).
* Keys are **HMAC-SHA256** digests under a key derived from `SECRET_KEY` (a separate key). Raw
  IPs, user ids, key ids and tokens are never stored. Limits per minute: login and refresh **per
  IP** (20, separate buckets), authenticated user 300, API key 600 (settings).
* Over the limit: **429** with `Retry-After` in the standard error shape.
* Old windows are purged every 10 minutes by the existing worker loop.
* **Client IP:** with `TRUSTED_PROXY_HOPS=1` the address is the last `X-Forwarded-For` entry (the
  one Caddy appended). Anything the client wrote to its left is ignored, so a forged header can
  neither pick its own address nor frame someone else. If the header is missing or invalid the TCP
  peer is used. IPv6 clients share one bucket per /64. Set `TRUSTED_PROXY_HOPS=0` if the api is
  ever exposed without a proxy.
* **Failure policy:** if the counter database is unreachable, login and refresh **fail closed**
  (503), every other route **fails open**; both are logged (no identifiers in the log).
* **Limits to know:**
  * **Fixed windows allow a burst of up to 2x the limit** across a window boundary.
  * UNLOGGED: a database crash empties the counters (everyone gets a fresh allowance); they are
    not replicated.
  * Changing `SECRET_KEY` restarts all counters.
  * A single hot bucket serialises on one row; fine at these rates, not for tens of thousands of
    requests per second on one key.
  * An attacker with many IP addresses is only limited per address.

## 4. Response headers and CORS (`headers.py`, `cors.py`)
Always: `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
`X-Frame-Options: DENY`, `Content-Security-Policy: frame-ancestors 'none'`. Default
`Cache-Control: no-store` unless the route sets its own (the logo route does).
CORS comes only from `CORS_ALLOWED_ORIGINS` (exact origins, default none); `*`, wildcards and paths
are refused at startup; credentials are never allowed (the API uses bearer tokens).
**HSTS is a deployment step at the edge**: add `Strict-Transport-Security` in the Caddy site block
after confirming HTTPS works for the domain and every sub-domain you care about. This task does not
touch the Caddyfile.

## 5. Tenant isolation self-check (`isolation.py`)
At startup (staging and production) the process **refuses to start** if the runtime database role
is a superuser or has `BYPASSRLS`, or if any table with a `tenant_id` column lacks enabled **and
forced** row level security or a policy (exception: `webhook_events`, by design). A check that
cannot run is treated as failed. In `local` it only warns. `/health/ready` shows
`tenant_isolation: {ok, problems, tables_checked}` once the check ran (counts only; names go to
the log). **Limits:** it checks configuration at start, not policy expressions and not later
changes; the isolation tests in CI cover the expressions.

## 6. Log and error hygiene (`redaction.py`)
One logging filter on the JSON handler redacts `password`, `token`, `secret`, `authorization`,
`cookie`, `api key` and `key_hash` values in messages, arguments, extra fields (nested), exception
text, `Bearer`/`Basic` tokens, credentials inside URLs and sensitive query parameters. Sentry
`before_send` and `before_breadcrumb` strip Authorization/cookie/API-key headers, cookies, request
bodies and query strings and drop any user object; `send_default_pii` stays off.
**Limits:** pattern based. A secret with no key name and no recognisable shape cannot be detected.
The rule is still "do not log secrets". Request bodies are never logged by this code.

## 7. How it is wired into the app

| Where | What |
|---|---|
| `main.py` | `install_security(app, settings)` after P3's error handlers (so there is ONE error shape), before the request-id middleware; `GET /audit` mounted with `require("audit:read")`; the startup isolation check uses the app's own engine |
| `POST /auth/login`, `POST /auth/refresh` | `ip_limit(...)` dependency: per client address, **fails closed** (503 if the counter store is down) |
| `current_user` (every user route) | `enforce_limit(SCOPE_USER, user_id)` right after the token signature is verified, before any database work; fails open |
| `require_scope` (API-key routes) | `enforce_limit(SCOPE_API_KEY, key_id)` after the key is authenticated; fails open |
| `client_info()` | the address comes from the trusted hop of `X-Forwarded-For`, never the raw TCP peer (behind Caddy that is always the proxy); user agent is cleaned and capped |
| `record_event()` (P3, used by P4 too) | now calls the single audit writer: redaction, valid IP or NULL, user agent, request id |
| P3 request bodies | reject unknown fields (`ExactModel`); strings are not trimmed, so passwords are taken exactly as typed |

**One error shape** for the whole API: `{"error": {"code", "message"}}` (the request id is in the
`X-Request-ID` header). A 422 never lists field names or values.

**Proof in tests:** `tests/db/test_p5_wiring.py` (limits, real client address, audit rows,
`GET /audit`, cross-workspace ids, strict bodies, size limits, isolation report) and
`tests/db/test_p5_audit_coverage.py` (a test fails if a route that changes data has no audit
case, or an exemption without a written reason). Demo: `./scripts/p5_demo.sh`.

**Not done on purpose / limits**
* Requests with an invalid or missing token are not counted per user (there is no identity yet).
  A flood of garbage tokens costs one signature check each, no database work.
* Fixed one-minute windows allow up to twice the limit across a window edge.
* `POST /auth/refresh` writes no audit event on success (a rotation is not a change); replaying
  an old token is logged as `auth.refresh_reuse_detected`.
* The 1,000-item JSON list and 1 MiB body limits will not fit a bulk ingest endpoint: that route
  will need its own rule in `request_limits.py` when it exists.
