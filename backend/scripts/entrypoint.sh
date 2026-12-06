#!/bin/sh
# Container entrypoint: optionally apply database migrations, then run the command.
# Only the api service sets RUN_MIGRATIONS=true (see docker-compose.yml), so the
# worker never races it. The worker starts only after the api is healthy.
set -eu

if [ "${RUN_MIGRATIONS:-false}" = "true" ]; then
  echo "Applying database migrations (alembic upgrade head)..."
  alembic upgrade head
fi

exec "$@"
