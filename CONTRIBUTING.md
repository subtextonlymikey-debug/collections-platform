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

1. No direct pushes to `main` or `develop`. Everything is a pull request.
2. At least **one approving review**. All CI checks must pass (they block the merge).
3. Never commit secrets or `.env` files. Run `pre-commit install` once per clone.
4. New environment variable? Add it to `.env.example` (a test fails if you forget) and to
   the docs.
5. Database changes need an Alembic migration that works with the previous release too
   (add first, remove later), because rollbacks do not undo migrations.
6. Use clear commit messages, e.g. `feat: ...`, `fix: ...`, `chore: ...`, `docs: ...`.

## Checks you can run locally

```bash
docker compose run --rm --no-deps api ruff check .
docker compose run --rm --no-deps api pytest
docker compose run --rm --no-deps web npm run lint
docker compose run --rm --no-deps web npm test
```
