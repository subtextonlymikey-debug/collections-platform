# Contributing

## Branches

| Branch | Purpose | Deploys to |
|---|---|---|
| `main` | Released code. Protected. | production (after manual approval) |
| `develop` | Integration branch. Protected. | staging (automatic) |
| `feature/<name>` | One piece of work, branched from `develop` | nothing |

```bash
git switch develop && git pull
git switch -c feature/short-name
# ...work, commit...
git push -u origin feature/short-name      # then open a PR into develop
```

Releases: open a PR `develop` -> `main`. After CI passes and a reviewer approves, merging it
starts the production deployment, which waits for a second, manual approval in GitHub.

## Rules

1. No direct pushes to `main` or `develop`, for anyone including admins. Everything is a pull
   request.
2. All CI checks must pass before merge (`secret-scan`, `backend`, `web`, `infra`, `agent`,
   `docker`). GitHub blocks the merge button until they are green and the branch is up to date.
3. Reviews: see "Reviews" below.
4. Never commit secrets or `.env` files. Run `pre-commit install` once per clone.
5. New environment variable? Add it to `.env.example` (a test fails if you forget) and to
   the docs.
6. Database changes follow the "Migrations" rules below.
7. Every task ships with its own automated tests. A task is not done until CI is green and
   its proof (log, link or screenshot) is attached to the PR.
8. Use clear commit messages, e.g. `feat: ...`, `fix: ...`, `chore: ...`, `docs: ...`.

## Reviews

The rule depends on team size. It is set with `REQUIRED_APPROVALS` in
`infra/scripts/setup-github.sh` and applies to `main` and `develop`.

| Team | Approvals required | Why |
|---|---|---|
| One developer (today) | **0** | GitHub never lets an author approve their own PR, so "1 approval" would make every merge impossible. A PR and green CI are still mandatory and admins cannot bypass them, so CI is the reviewer. |
| Two or more developers | **1**, from someone other than the author | A second pair of eyes on every change. |

When a second developer joins, run
`REPO=org/repo REVIEWERS="a,b" REQUIRED_APPROVALS=1 ./infra/scripts/setup-github.sh` and
change the table above in the same PR. Production deploys additionally wait for manual
approval by the people in `REVIEWERS` (GitHub Environment `production`).

## Migrations

**Rolling back a deploy does not undo database migrations.** After a rollback the previous
release's code runs against the newer schema, so every migration must be **backward compatible
with the previous release**: add first, remove in a later release.

| You want to | Do it like this |
|---|---|
| Remove a column or table | Release N: stop using it in code. Release N+1 (after N is live and stable): migration that drops it. |
| Rename a column or table | Add the new one, write to both, move readers, then drop the old one in a later release. |
| Add a NOT NULL column | Add it nullable or with a `server_default`; tighten later, once old code no longer writes NULL. |
| Change a column type | Add a new column, backfill, switch the code, drop the old column later. |

How it is enforced:

* **CI:** `python backend/scripts/check_migrations.py` (step "Migrations are backward
  compatible" in the `backend` job) fails the PR when `upgrade()` drops or renames things,
  changes a type, sets NOT NULL, or adds a NOT NULL column without a default.
* **Deliberate exception:** put `# backward-compat: <reason>` on the line above the
  operation (for example "column unused since release 2026-12-20"). The reason is mandatory
  and the PR checklist makes the author confirm it.
* **PR checklist:** the "Database change?" item in `.github/PULL_REQUEST_TEMPLATE.md`.

Adding a table? Follow the checklist in `docs/database.md` > "Adding a table" (tenant_id, row level
security, grants, updated_at trigger, naming). A test fails if a tenant table has no RLS.

## Checks you can run locally

```bash
docker compose run --rm --no-deps api ruff check .
docker compose run --rm --no-deps api pytest
docker compose run --rm --no-deps web npm run lint
docker compose run --rm --no-deps web npm test
```
