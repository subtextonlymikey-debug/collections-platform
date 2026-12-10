# Replaying P3 onto `develop` (P3 is a layer, never a rewrite)

P3 was developed against a stand-in P2 branch because the merged `develop` (PR #4) was not reachable
from the authoring environment. The six commits are written to be replayed unchanged except for the
adaptation points below. Nothing in P1 or P2 is moved, renamed or rewritten.

## What P3 touches

* **New files only** (own places): `backend/app/auth/`, `backend/app/api/{auth,users,api_keys,agent}.py`,
  `backend/app/cli.py`, two migrations (`*_auth_*`), `backend/tests/test_auth_*.py`,
  `backend/tests/auth_support.py`, `docs/auth.md`, `docs/p3-replay.md`, `scripts/p3_demo.*`,
  `scripts/check_p3_layering.sh`.
* **Plug-in edits** (additive; each is a few lines): `config.py` (auth settings), `main.py` (router
  registration, error handlers, one middleware), `models/__init__.py` (one import line),
  `requirements.txt` (`argon2-cffi`, `PyJWT`), `docker-compose.yml` (env pass-through), `.env.example`.
* P2 models, tables, policies and grants are changed only by the two additive migrations. The new `users` /
  `api_keys` columns are declared from `app/auth/models.py` on the shared metadata (so `alembic check` agrees
  with the migrations) and are read/written with Core statements; the P2 ORM classes are untouched.

`./scripts/check_p3_layering.sh develop` lists every changed file and fails if one is outside this set.

## Replay

```bash
git fetch origin && git switch -c feature/p3-auth origin/develop
git remote add p3 ../platform-p1-p2-p3-v2.bundle && git fetch p3 feature/p3-auth-v2
git cherry-pick 08c80b8^..927abf3        # the six P3 commits on feature/p3-auth-v2 (or: git am p3-patches/*.patch)
```

On conflicts in `config.py`, `main.py`, `models/__init__.py`, `requirements.txt`, `docker-compose.yml` or
`.env.example`: keep both sides (P3 only adds lines).

## Adaptation points (the only places that depend on the P2 base)

| # | Where | Change |
|---|---|---|
| 1 | `migrations/versions/20261208_auth_columns_refresh_tokens.py` | `down_revision`: here `"0008_indexes"`, on `develop` it must be `"0008_tenants_rls"`. Migration `0010` stays on top of `0009`. |
| 2 | `tests/auth_support.py` | The `auth_env` fixture uses the existing `db` / `make_settings` fixtures. Point it at `tests/db/conftest.py` (`alembic_config()` and its database fixture) so no P3 test reads the process environment. This is the only test-support file P3 owns. |
| 3 | `app/auth/service.py`, `app/auth/dependencies.py`, `app/api/auth.py` | All tenant access goes through `tenant_session(tenant_id, engine)`. If `develop`'s signature differs, adapt those call sites (`system_session` is not used by P3). |
| 4 | `migrations/..._auth_rls_and_lookup_functions.py` | Constants `ROLE = "app_runtime"` and the policy name `tenant_isolation` / condition `app.tenant_id` mirror P2. If `db_roles.py` or the RLS migration on `develop` differ, change those constants. |
| 5 | `app/auth/models.py` | Imports `User` and `ApiKey` from `app.models.identity`. If `develop` already contains any of the new columns or the `key_prefix` unique index, remove the duplicate from `app/auth/models.py` and from migration `0009`. |
| 6 | P2 tests with exact table sets | Three P2 assertions require the table set to be exactly P2's (`EXPECTED_TABLES` in the migration round trip, the `id`-default count, and `test_models_cover_every_table`). P3 must add the `refresh_tokens` table, so those assertions cannot pass unchanged. They need a one-line additive allowance (for example `EXPECTED_TABLES | {"refresh_tokens"}`). P3 does not edit them; this needs your decision. If `develop`'s P2 tests already tolerate extra tables, nothing is needed. |

## PostgreSQL 13, 16, 18

Nothing in P3 uses a feature newer than PostgreSQL 13 (`DO` blocks, `format('%I')`, `CREATE POLICY`,
`SECURITY DEFINER` with a fixed `search_path`, `interval * integer`, `FOR UPDATE`, `gen_random_uuid()`).
The tests use `CREATE/DROP DATABASE ... WITH (FORCE)` only through the P2 fixtures (PostgreSQL 13+). This is
a code review, **not a test result**: the matrix has not been run.

## Proof checklist (to be attached to the PR)

- [ ] CI green on PostgreSQL 13, 16 and 18, including all earlier P1/P2 tests
- [ ] `./scripts/p3_demo.sh | tee p3-transcript.txt` from a fresh clone
- [ ] `./scripts/check_p3_layering.sh develop` output
- [ ] Decision on item 6
