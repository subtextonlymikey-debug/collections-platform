# Platform monorepo

One repository for everything: API, background worker, web app, Windows agent, docs and
infrastructure.

| Folder | What it is |
|---|---|
| `backend/` | FastAPI (Python 3.11): API, worker, Alembic migrations |
| `web/` | Next.js web app |
| `agent/` | Windows agent (Python, runs on a Windows PC, not in Docker) |
| `infra/` | Caddy config, deploy scripts, GitHub setup script, server guide |
| `docs/` | Documentation (start with `docs/platform-overview.md`) |

## Start in under 10 minutes

You need **Git** and **Docker** (Docker Desktop on Windows/macOS, or Docker Engine +
Compose v2 on Linux). Nothing else. Python and Node are not required on your machine.

```bash
git clone <repo-url> platform && cd platform
cp .env.example .env          # Windows PowerShell: Copy-Item .env.example .env
docker compose up --build
```

The first start downloads images and builds (about 3 to 6 minutes); later starts take
seconds. Wait until the log settles, then check:

| What | URL | Expected |
|---|---|---|
| Web page | http://localhost | "Web app is running", "Backend /health: OK" |
| Backend health | http://localhost/api/health | `{"status":"ok", ...}` |
| Backend readiness (database) | http://localhost/api/health/ready | `{"status":"ok","database":"ok"}` |
| Backend directly | http://localhost:8000/health | same as above |
| API docs (local only; hidden on staging and production) | http://localhost:8000/docs | Swagger UI |

`docker compose ps` should show `api`, `worker`, `web`, `postgres` and `caddy` as **healthy**.
`migrate` runs once and shows as `exited (0)`: that is correct.

### Everyday commands

```bash
docker compose up            # start (hot reload: edit code, services reload automatically)
docker compose down          # stop; database data is KEPT (named volume)
docker compose down -v       # stop and DELETE the local database (fresh start)
docker compose logs -f api   # follow one service's logs (JSON lines)
docker compose run --rm migrate                      # apply migrations (also runs on `up`)
docker compose run --rm --no-deps api pytest      # backend tests
docker compose run --rm --no-deps web npm test    # web tests
```

`make` shortcuts exist for all of these (`make up`, `make test`, `make lint`, ...).

### Troubleshooting

| Symptom | Fix |
|---|---|
| `port is already allocated` on 80 | Set `HTTP_PORT=8081` in `.env` and open http://localhost:8081 |
| `variable is not set` error on start | You skipped `cp .env.example .env` |
| Backend exits with "Invalid configuration" | Read the message; it lists every wrong variable |
| Code changes not picked up (Windows) | Keep the repo inside the WSL2 filesystem or enable file sharing; polling is already on |
| Web page says "Backend /health: unreachable" | Open it via http://localhost (Caddy), not :3000 |

## How we work

* Branches: `main` (protected, = production), `develop` (= staging), `feature/<name>`.
* Every change goes through a pull request with **at least one review**; CI must be green.
* Details: [CONTRIBUTING.md](CONTRIBUTING.md). Environments and deployment:
  [docs/platform-overview.md](docs/platform-overview.md) and [infra/README.md](infra/README.md).

## Configuration and secrets

All settings are environment variables. `.env.example` lists **every** variable (no real
values). Real secrets live only in the environment's own `.env` on its server, never in git.
A pre-commit hook and a CI job block commits that contain secrets. The backend validates
its settings at startup and exits with a clear message if something is missing or unsafe.

Enable the local hook once: `pip install pre-commit && pre-commit install`.
