# Infrastructure guide

What lives here: `caddy/Caddyfile` (reverse proxy + HTTPS), `docker-compose.deploy.yml`
(overlay used on servers), `scripts/deploy.sh` (runs on the server), `scripts/setup-github.sh`
(one-time GitHub configuration).

## One-time setup, in this order

### 1. Create the GitHub repository and push

Create an empty repository, then push `main` and `develop` (see the delivery notes). Do the
GitHub configuration (step 3) only after both branches exist.

### 2. Prepare each server (do it twice: staging, production)

Any Linux VM with 2 GB RAM or more works. Staging and production should be **separate
servers** (or at minimum separate directories with a different `COMPOSE_PROJECT_NAME`).

1. Point a DNS `A` record at the server (`staging.example.com`, `app.example.com`).
2. Install Docker Engine with the Compose plugin; open ports 80 and 443 only (plus SSH).
3. Create a deploy user and allow it to run Docker:
   `sudo adduser deploy && sudo usermod -aG docker deploy`
4. Create the SSH key pair used by GitHub Actions on your own machine (never on the server):
   `ssh-keygen -t ed25519 -f deploy_key -C github-actions -N ""`
   Put `deploy_key.pub` into `/home/deploy/.ssh/authorized_keys` on the server.
5. Create the app directory and the **real `.env`** (only on the server). Releases are
   deployed into `releases/<id>/` below it and `current` points to the active one:
   ```bash
   sudo mkdir -p /opt/app && sudo chown deploy:deploy /opt/app
   cd /opt/app && cp /path/to/.env.example .env && chmod 600 .env && nano .env
   ```
   Set at minimum: `ENVIRONMENT` (`staging` or `production`), `APP_DOMAIN`,
   `CADDY_SITE_ADDRESS` (same host name), `ACME_EMAIL`, a **new** strong `POSTGRES_PASSWORD`,
   the two database URLs below, a new `SECRET_KEY`, `SENTRY_DSN` and `WEB_SENTRY_DSN`.

   **Two database URLs are required** (the deploy fails without either; replace every
   `local-dev-only` value):

   | Variable | Role | Used by |
   |---|---|---|
   | `DATABASE_URL` | **owner**: the user created by `POSTGRES_USER`; matches `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | only the one-shot `migrate` service |
   | `APP_DATABASE_URL` | **runtime**: a *different* user name with its *own* new password, e.g. `postgresql+psycopg://app_runtime_login:<new password>@postgres:5432/<POSTGRES_DB>` | `api` and `worker` (and `migrate`, which creates this user) |

   You do **not** create the runtime user by hand: `migrate` creates it, makes it a member of the
   `app_runtime` group role, and re-applies its password on every deploy (so rotating it means
   editing `APP_DATABASE_URL` and redeploying). It is not the table owner and cannot bypass
   row level security. The backend refuses to start if both URLs use the same user.
   Optional: `MIGRATION_LOCK_TIMEOUT_MS` (default 5000), `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`,
   `DB_POOL_TIMEOUT_SECONDS`, `DB_POOL_RECYCLE_SECONDS`, `DB_STATEMENT_TIMEOUT_MS`.

   **Before the first deploy that includes P2, add `APP_DATABASE_URL` to the existing server
   `.env`** (staging and production), otherwise `docker compose` stops with
   `APP_DATABASE_URL is required`.
   `COMPOSE_PROJECT_NAME` **must be set** (keeps the database volume the same across
   releases; `deploy.sh` refuses to run without it). WhatsApp and Razorpay values are
   optional until those features exist; if empty the backend logs a warning at
   startup. Do **not** set `IMAGE_TAG`/`IMAGE_PREFIX` here; deployments provide them. The
   backend will refuse to start if `SENTRY_DSN` is missing or anything is still a placeholder.

### 3. Configure GitHub (branch protection, approvals)

```bash
gh auth login
REPO=your-org/your-repo REVIEWERS="alice,bob" ./infra/scripts/setup-github.sh
```

This protects `main` and `develop` (pull request + all CI checks + `REQUIRED_APPROVALS`
approving reviews, default 0 for a single developer, see CONTRIBUTING.md; no force pushes;
applies to admins too), reads the result back from GitHub and fails if it differs and creates the `staging` and `production`
environments (production requires approval from `REVIEWERS`). Private repositories need a
paid GitHub plan for protection rules and required reviewers.

Then add, **per environment** (Settings > Environments):

| Type | Name | Value |
|---|---|---|
| Secret | `SSH_HOST` | server address |
| Secret | `SSH_USER` | `deploy` |
| Secret | `SSH_PRIVATE_KEY` | contents of `deploy_key` |
| Secret | `SSH_KNOWN_HOSTS` | output of `ssh-keyscan -t ed25519 <server>` (verify the fingerprint) |
| Variable | `DEPLOY_PATH` | `/opt/app` |
| Variable | `APP_URL` | `https://staging.example.com` / `https://app.example.com` |

Deploys stay **off** until you create the repository variables `STAGING_ENABLED` and
`PRODUCTION_ENABLED` (Settings > Secrets and variables > Actions > Variables) with the
value `true`. Until then the deploy jobs are skipped instead of failing for lack of a
server.

If GHCR packages are created private (default), nothing else is needed: the deploy job logs the
server in to ghcr.io with its short-lived `GITHUB_TOKEN`.

## Verifying the "done" criteria

| Check | How |
|---|---|
| Fresh clone runs | `cp .env.example .env && docker compose up` then open http://localhost and http://localhost/api/health. CI performs the same steps in the `docker` job on every PR. |
| Bad PR is blocked | `REPO=org/repo ./infra/scripts/prove-branch-protection.sh` opens a PR with an unused import, waits for CI to fail and shows that GitHub refuses the merge. |
| Secret is blocked | Add `AWS_SECRET_ACCESS_KEY=...` style text or a `.env` file and commit: the pre-commit hook rejects it; if skipped, the `secret-scan` job fails the PR. |
| Merge to develop updates staging | Merge any PR into `develop`, watch "Deploy staging" in the Actions tab. |
| Production needs approval | Merge `develop` into `main`; "Deploy production" pauses at the `production` environment until a reviewer approves. |
| Sentry connected | Locally call `GET http://localhost/api/debug/sentry-error` (with `SENTRY_DSN` set in `.env`): the error appears in Sentry. The route and `/docs` exist only when `ENVIRONMENT=local`. |

## Operating notes

* **Migrations:** every deploy first runs the one-shot `migrate` service (`alembic upgrade head`,
  as the owner role). `api` and `worker` start only after it exits successfully, and they never
  receive `DATABASE_URL`. A migration that cannot get a lock within `MIGRATION_LOCK_TIMEOUT_MS`
  fails the deploy instead of blocking traffic; re-run the deploy at a quieter moment. Needs Docker
  Compose v2.20 or newer on the server (`docker compose version`), because `up --wait` must
  accept a service that finishes. To run migrations by hand:
  `docker compose -f docker-compose.yml -f infra/docker-compose.deploy.yml run --rm migrate`.

* **Releases:** every deploy extracts into a fresh `releases/<sha>-<run>-<attempt>/` folder
  (files deleted from the repo cannot linger), and `current` is switched to it only after
  every health check passes. The last 3 healthy releases are kept.
* **Rollback:** `deploy.sh` rolls back automatically if the new version is unhealthy (images
  only: **migrations are not undone**, see CONTRIBUTING.md > Migrations). To go back
  manually: re-run the "Deploy" workflow on an older commit.
* **Data:** PostgreSQL data is in the `postgres_data` Docker volume; it survives restarts and
  deployments. **Backups are not part of P1**; set up scheduled `pg_dump` to off-server
  storage before real customer data arrives.
* **Logs:** `docker compose -f docker-compose.yml -f infra/docker-compose.deploy.yml logs -f api`
  (JSON lines, searchable by `request_id`). Containers rotate logs at 5 x 10 MB.
* **Rotating a secret:** edit the server `.env`, then re-run the deploy workflow (or
  `docker compose ... up -d`).
