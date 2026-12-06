## What and why
<!-- One or two sentences. Link the task/issue. -->

## Checklist
- [ ] Branch is `feature/<name>` and targets `develop` (only `develop` -> `main` releases target `main`)
- [ ] CI is green (lint, tests, Docker build, secret scan)
- [ ] No secrets, keys, passwords or hardcoded URLs added
- [ ] New environment variable? Added to `.env.example` **and** documented in the README/docs
- [ ] Database change? Alembic migration included and backward compatible
- [ ] Docs updated (anything not documented does not exist)
