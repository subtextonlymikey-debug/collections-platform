# Platform overview (P1 skeleton)

**Folders.** `backend/` FastAPI API + worker + Alembic. `web/` Next.js. `agent/` Windows
agent (runs on a PC, not in Docker). `infra/` Caddy config, deploy scripts, server guide.
`docs/` this note. `.github/` CI/CD workflows.

**Services (docker compose).** `api` and `worker` (same backend image), `web`, `postgres`
(data in the `postgres_data` volume), `caddy` (the only public entry: `/api/*` goes to the
API, everything else to the web app). Every service has a health check.

## Run it locally

1. `cp .env.example .env`
2. `docker compose up --build`
3. Open http://localhost (web) and http://localhost/api/health (backend). Edit code and
   services reload automatically. Stop with `docker compose down` (data is kept).

## Environments

| | local | staging | production |
|---|---|---|---|
| Where | your PC | own server | own server |
| Domain | localhost | `CADDY_SITE_ADDRESS` | `CADDY_SITE_ADDRESS` |
| Database / secrets | local `.env` | own DB, own `.env` on the server | own DB, own `.env` on the server |
| Updated by | you | merge to `develop` (automatic) | merge to `main` + manual approval |

Staging runs the same compose files and the same images as production. Only the `.env`
differs. The backend refuses to start outside `local` with placeholder values, missing
WhatsApp/Razorpay/Sentry settings, or live Razorpay keys on staging.

## Deploy

* **Staging:** merge a PR into `develop`. GitHub Actions re-runs the checks, builds the
  `backend` and `web` images, pushes them to GHCR and rolls the staging server to them.
* **Production:** open a PR `develop` -> `main`, get it reviewed, merge. Checks run, then the
  job waits for an approval from a required reviewer (GitHub Environment `production`), then
  deploys. A deploy that does not become healthy is rolled back to the last good version
  automatically (database migrations are not rolled back, so keep them backward compatible).
* **One-time setup** (servers, secrets, branch protection): `infra/README.md`.

## Basics every service has

JSON logs with a `request_id` (Caddy creates it, backend and web log it, responses return
`X-Request-ID`). Backend `GET /health` (alive) and `/health/ready` (database reachable).
Sentry for backend, worker, web and agent (set the DSN variables). Alembic migrations with an
empty baseline. Settings only from environment variables, listed in `.env.example`.
