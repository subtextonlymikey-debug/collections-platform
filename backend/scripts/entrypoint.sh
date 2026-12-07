#!/bin/sh
# Container entrypoint: runs the command. It does NOT apply migrations: those run in the one-shot
# "migrate" service (docker-compose.yml), the only container that holds the owner database URL.
set -eu

exec "$@"
