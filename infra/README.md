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
5. Create the app directory and the **real `.env`** (only on the server):
   ```bash
   sudo mkdir -p /opt/app && sudo chown deploy:deploy /opt/app
   cd /opt/app && cp /path/to/.env.example .env && chmod 600 .env && nano .env
   ```
   Set at minimum: `ENVIRONMENT` (`staging` or `production`), `APP_DOMAIN`,
   `CADDY_SITE_ADDRESS` (same host name), `ACME_EMAIL`, a **new** strong `POSTGRES_PASSWORD`
   and matching `DATABASE_URL`, a new `SECRET_KEY`, `SENTRY_DSN`, `WEB_SENTRY_DSN`, WhatsApp
   and Razorpay values (`rzp_test_` on staging, `rzp_live_` on production). Do **not** set
   `IMAGE_TAG`/`IMAGE_PREFIX` here; deployments provide them. The backend will refuse to start
   if anything is missing, still a placeholder, or the Razorpay key type is wrong.

### 3. Configure GitHub (branch protection, approvals)

```bash
gh auth login
REPO=your-org/your-repo REVIEWERS="alice,bob" ./infra/scripts/setup-github.sh
```

This protects `main` and `develop` (pull request + 1 approving review + all CI checks,
no force pushes, applies to admins too) and creates the `staging` and `production`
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

If GHCR packages are created private (default), nothing else is needed: the deploy job logs the
server in to ghcr.io with its short-lived `GITHUB_TOKEN`.

## Verifying the "done" criteria

| Check | How |
|---|---|
| Fresh clone runs | `cp .env.example .env && docker compose up` then open http://localhost and http://localhost/api/health. CI performs the same steps in the `docker` job on every PR. |
| Bad PR is blocked | Open a PR that adds `import os` (unused) to `backend/app/main.py`: the `backend` job fails on `ruff check` and the merge button is disabled. |
| Secret is blocked | Add `AWS_SECRET_ACCESS_KEY=...` style text or a `.env` file and commit: the pre-commit hook rejects it; if skipped, the `secret-scan` job fails the PR. |
| Merge to develop updates staging | Merge any PR into `develop`, watch "Deploy staging" in the Actions tab. |
| Production needs approval | Merge `develop` into `main`; "Deploy production" pauses at the `production` environment until a reviewer approves. |
| Sentry connected | On local/staging call `GET /api/debug/sentry-error`: the error appears in Sentry (route is not mounted in production). |

## Operating notes

* **Rollback:** `deploy.sh` rolls back automatically if the new version is unhealthy. To go
  back manually: re-run the "Deploy" workflow on an older commit, or on the server run
  `IMAGE_PREFIX=ghcr.io/org/repo IMAGE_TAG=<old-sha> bash infra/scripts/deploy.sh`.
* **Data:** PostgreSQL data is in the `postgres_data` Docker volume; it survives restarts and
  deployments. **Backups are not part of P1**; set up scheduled `pg_dump` to off-server
  storage before real customer data arrives.
* **Logs:** `docker compose -f docker-compose.yml -f infra/docker-compose.deploy.yml logs -f api`
  (JSON lines, searchable by `request_id`). Containers rotate logs at 5 x 10 MB.
* **Rotating a secret:** edit the server `.env`, then re-run the deploy workflow (or
  `docker compose ... up -d`).
