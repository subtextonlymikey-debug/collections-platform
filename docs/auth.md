# Authentication and roles (P3)

Backend only. Every check is made on the server **and** in the database (P2 row level security).
Nothing here weakens tenant isolation: after authentication every query runs inside
`tenant_session(tenant_id)`.

## Login flow

1. `POST /auth/login` with **workspace code** (the tenant slug), e-mail and password.
2. The API calls the database function `auth_find_login_user(workspace, email)` (see below) to find
   the one matching user before any tenant is known, verifies the password with Argon2id, and
   applies the lockout rules.
3. Success returns a short-lived **access token** (JWT) and sets a rotating **refresh token**.
   Web clients (`client_type: "web"`, the default) get the refresh token only as an `HttpOnly`,
   `SameSite=Lax` cookie (`Secure` outside local) limited to the refresh path. Non-browser clients
   (`client_type: "native"`) also get it in the JSON body and may send it back in the body.
4. Every failure returns the same answer: `401 {"error": {"code": "invalid_credentials", "message": "Invalid workspace, email or password"}}`
   (wrong password, unknown e-mail, unknown workspace, locked account, disabled user or suspended workspace).
   For unknown accounts a dummy hash is verified so response time does not reveal which e-mails exist.

Why workspace + e-mail + password: the same e-mail may exist in several workspaces (an accountant
serving several clients), so the workspace code makes each login unambiguous and needs no schema
change. *Later:* single e-mail login with a workspace chooser, and one person in several workspaces.

## Tokens

| | Access token | Refresh token |
|---|---|---|
| Form | JWT, HS256 only, `kid` header (`v1`) | `<tenant id hex>.<32 random bytes, URL-safe>` |
| Lifetime | 15 min (`ACCESS_TOKEN_TTL_MINUTES`) | 30 days (`REFRESH_TOKEN_TTL_DAYS`), single use |
| Claims | `sub` user id, `tid` tenant id, `role`, `sid` session id, `tv` token version, `iss`, `aud`, `iat`, `exp`, `jti` | - |
| Stored | nowhere | SHA-256 hash only (`refresh_tokens.token_hash`) |
| Client keeps it | in memory (never local storage) | HttpOnly cookie (web) |

* Algorithm is pinned in code: `none` and every other algorithm are rejected. `exp`, `iss`, `aud` and
  all claims are required; 30 seconds of clock skew are allowed. The signing key is derived from
  `SECRET_KEY` (separate derived keys for JWTs and API keys). A new `kid` can be added to rotate it.
* `tv` (token version) is an addition to the claim list in the brief: it is how a password change or
  reset invalidates every old access token at once.
* **Rotation:** each refresh retires the used token and issues a new one in the same *family* (one
  family = one login session = the `sid` claim). **Reuse:** presenting an already-used token is treated
  as theft: the whole family is revoked and the event `auth.refresh_reuse_detected` is recorded.
* The refresh token carries the tenant id only so the endpoint can pick the right tenant before any
  lookup; the 32 random bytes are the secret. Using a token with another tenant's prefix finds nothing.
* **Every request re-checks the database** (one indexed lookup inside `tenant_session(tid)`): the user
  still exists and is active, the workspace is active, the role and `token_version` equal the token's,
  and the session (`sid`) is not revoked. A disabled user, a role change, a password change or a
  logout therefore takes effect on the very next request, not after 15 minutes.
* `POST /auth/logout` revokes this session, `POST /auth/logout-all` all of the user's sessions,
  `POST /auth/change-password` bumps `token_version`, revokes the other sessions and returns a fresh
  access token. `GET /auth/sessions` lists the user's own active sessions (no tokens).

## Passwords

Argon2id (`argon2-cffi`, parameters are settings: `ARGON2_TIME_COST`, `ARGON2_MEMORY_KIB`,
`ARGON2_PARALLELISM`), Unicode NFKC normalisation, 12 to 128 characters, no null bytes, not the user's
e-mail, not in the built-in list of common passwords (`app/auth/common_passwords.txt`). Hashes are
upgraded on login when the parameters change. Passwords and hashes are never logged or returned.
Owner-set (temporary) passwords set `must_change_password`: until it is changed, only
`POST /auth/change-password` and `POST /auth/logout` work (everything else answers 403
`password_change_required`).

## Brute-force protection (per account)

After `LOGIN_MAX_FAILURES` (5) failed logins the account is locked for `LOGIN_LOCK_MINUTES` (15). A
locked account answers exactly like a wrong password (no "locked" message). Success resets the counter.
A wrong *current password* in change-password counts as a failure too. Events are recorded.

## Roles and permissions

One table in code (`app/auth/permissions.py`); routes declare what they need with
`Depends(require("invoices:write"))`; the default is deny. This table is generated from the code and a
test fails if it is out of date.

| Permission | owner | accountant | staff | viewer |
|---|---|---|---|---|
| `parties:read` | yes | yes | yes | yes |
| `parties:write` | yes | yes | yes | - |
| `parties:merge` | yes | yes | - | - |
| `invoices:read` | yes | yes | yes | yes |
| `invoices:write` | yes | yes | yes | - |
| `invoices:approve` | yes | yes | yes | - |
| `payments:read` | yes | yes | - | yes |
| `payments:record` | yes | yes | - | - |
| `reminders:read` | yes | yes | - | - |
| `reminders:configure` | yes | yes | - | - |
| `inbox:read` | yes | yes | yes | - |
| `inbox:reply` | yes | yes | yes | - |
| `reports:read` | yes | yes | - | yes |
| `settings:read` | yes | yes | - | - |
| `settings:manage` | yes | - | - | - |
| `users:manage` | yes | - | - | - |
| `apikeys:manage` | yes | - | - | - |
| `audit:read` | yes | yes | - | - |

`parties:merge` (merge duplicate customers, and see deleted customers) is for owner and accountant only.

Rules: only owners manage users and API keys; a user can never grant a role above their own; the last
active owner can never be disabled or demoted (also not by themselves); role and active-status changes
apply on the next request. Staff may approve invoice drafts and accountants may view the audit log
(product-owner defaults), viewers see parties, invoices, payments and reports read-only (phone numbers
included).

## User management and API keys (owner only)

`GET/POST /users`, `PATCH /users/{id}` (role, active flag), `POST /users/{id}/reset-password`
(new temporary password, revokes that user's sessions), `GET/POST /api-keys`, `DELETE /api-keys/{id}`.
Objects of another tenant answer **404**, exactly like missing ones.

**API keys** (for the Windows agent and other programs): `cpk_<8 hex public prefix>_<32 random bytes,
base64url>`. Only `HMAC-SHA256(server secret, full key)` is stored; comparison is constant-time. The full
key is returned once by `POST /api-keys` and can never be shown again. A key has a name, scopes
(`agent:sync`, `agent:heartbeat`, `api:read`), an optional bound data source, an optional expiry and
`revoked_at`; revocation and expiry are checked on every request. `last_used_at` is written at most once
a minute. A key only works on routes that accept keys with the scope they hold (in P3 that is
`GET /agent/whoami`, which lets an agent confirm its key); it can never call user routes and a user
token can never be used as a key. The bound data source is exposed on the principal
(`can_access_data_source`) for the routes that later parts add.

## Lookups before a tenant is known

Row level security hides every row until `app.tenant_id` is set, but login and API-key authentication
must find a row first. Two `SECURITY DEFINER` functions (migration `0010`) solve exactly that:
`auth_find_login_user(workspace, email)` and `auth_find_api_key(prefix)`. Each is owned by the owner
role, has `SET search_path = pg_catalog, public`, `REVOKE ALL ... FROM PUBLIC` and `EXECUTE` only for
`app_runtime`, matches with `=` only (no wildcards), returns at most one row and only the columns
authentication needs. Because RLS is *forced*, the owner role also has a `SELECT` policy on `users` and
`api_keys` (`auth_lookup_owner`); `app_runtime` is not covered by it. The `tenants` table is only read
(and inserted by the `create-owner --create-workspace` command); P3 never updates it.

## Create the first owner

There is no tenant API until P4, so the first owner is created from the command line, as the restricted
runtime role. The password is asked for interactively and never accepted as an argument:

```bash
docker compose exec api python -m app.cli create-owner --workspace acme --email you@acme.in \
    --name "Your Name" --create-workspace "Acme Traders"
```

`--create-workspace NAME` creates the workspace if it does not exist (otherwise it must already exist).
It refuses to overwrite an existing user. Scripts can use `--password-stdin`.

## Security events

Recorded in `audit_log` (with request id, IP) and in the structured log: `auth.login`,
`auth.login_failed` (reason: wrong_password, locked, account_disabled), `auth.logout`,
`auth.logout_all`, `auth.refresh_reuse_detected`, `auth.password_changed`,
`auth.change_password_failed`, `user.created`, `user.owner_created`, `user.role_changed`,
`user.disabled`, `user.enabled`, `user.password_reset`, `apikey.created`, `apikey.revoked`. Failed logins
for an unknown workspace/e-mail have no tenant to attach to, so they are only logged. Never included:
passwords, tokens, keys, hashes.

## Threat model

| Threat | What stops it |
|---|---|
| Stolen or guessed password | Argon2id, password policy, per-account lockout, identical failure answer, events recorded. (No IP throttling until P5.) |
| Stolen refresh token | Single use with rotation; reuse revokes the whole session; only a hash is stored; HttpOnly + SameSite cookie for browsers; 30-day lifetime. |
| Stolen access token | 15-minute lifetime; checked against the database on every request; logout, disable, role change and password change take effect at once. |
| Stolen API key | Only its HMAC is stored; scoped and optionally bound to one data source; revocable and expirable; immediate effect; cannot call user routes. |
| Forgotten permission check | Routes must declare a permission or scope (default deny); a test walks every route and fails if one has none. |
| User enumeration | Same error and similar timing for unknown workspace, unknown e-mail, wrong password and locked account; lookup functions are exact-match, one row, no listing. |
| Cross-tenant access | Every query runs inside `tenant_session` and PostgreSQL row level security; foreign objects answer 404; a token naming another tenant finds no user and is rejected. |
| Privilege escalation | Only owners manage users; no role above one's own; the last owner is protected; role is re-read from the database on each request. |
| Token forgery | One pinned algorithm, `none` rejected, required claims, issuer and audience checked, key derived from `SECRET_KEY`. |

## Operating notes

* `SECRET_KEY` signs access tokens **and** keys the hash of API keys. Changing it logs everyone out and
  invalidates every API key. Rotate it only on purpose (planned `kid` rotation covers tokens, not keys).
* Refresh and API-key lookups never need the tenant in advance; everything else is tenant-scoped.
* Proof of a fresh clone: `./scripts/p3_demo.sh | tee p3-transcript.txt` prints `alembic upgrade head`,
  `alembic check`, owner creation and the full transcript (login, `/auth/me`, wrong password, lockout,
  refresh rotation, reuse rejected, user creation, viewer refused with 403, cross-tenant 404, API key
  created, used and revoked).

## Known gaps

* Per-account lockout is described above; rate limiting per IP, user and API key is in
  docs/security.md.
* No e-mail based password reset or invitations until e-mail sending exists; owners set temporary passwords.
* No two-factor, social login or single sign-on yet (no columns reserved for them).
* One signing key (`kid v1`); rotation needs a second key added in code.
* Expired and rotated refresh tokens stay in `refresh_tokens` until a retention job (P5) removes them.
* Failed logins for unknown workspaces are logged but not stored in `audit_log` (no tenant to attach to).
* CSRF on the refresh cookie relies on `SameSite=Lax` and POST-only; add a token if cross-site embedding is ever needed.
* The `auth_lookup_owner` policy is only exercised in CI as a database superuser; on a managed database
  with a non-superuser owner, run the login tests once to confirm.
