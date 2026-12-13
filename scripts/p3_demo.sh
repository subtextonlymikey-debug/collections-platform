#!/usr/bin/env bash
# P3 proof: prints a transcript of login, /auth/me, wrong password, lockout, refresh rotation,
# reuse rejection, user creation, a viewer refused a write (403), cross-tenant 404 and API keys.
#
#   cp .env.example .env && docker compose up --build -d     # wait until healthy
#   ./scripts/p3_demo.sh | tee p3-transcript.txt
#
# Needs only Docker. It creates two throw-away workspaces with the command-line tool (the
# passwords are random and printed nowhere) and runs the demo inside the api container.
set -Eeuo pipefail
cd "$(dirname "$0")/.."

suffix="$(date +%s)${RANDOM}"
export A_WS="demo-a-${suffix}" B_WS="demo-b-${suffix}"
export A_EMAIL="owner@${A_WS}.invalid" B_EMAIL="owner@${B_WS}.invalid"
export A_PW="Demo-Owner-${suffix}-Aa1" B_PW="Demo-Owner-${suffix}-Bb2"

echo "=== services"
docker compose ps
echo
echo "=== alembic upgrade head"
docker compose run --rm -T migrate alembic upgrade head
echo
echo "=== alembic check (models and migrations must agree)"
docker compose run --rm -T migrate alembic check
echo
echo "=== create the first owners with the command-line tool"
printf '%s\n' "$A_PW" | docker compose exec -T api python -m app.cli create-owner \
  --workspace "$A_WS" --email "$A_EMAIL" --create-workspace "Demo A ${suffix}" --password-stdin
printf '%s\n' "$B_PW" | docker compose exec -T api python -m app.cli create-owner \
  --workspace "$B_WS" --email "$B_EMAIL" --create-workspace "Demo B ${suffix}" --password-stdin
echo
echo "=== demo"
# The demo script lives in scripts/ (outside the backend image); it is fed to Python on stdin.
docker compose exec -T \
  -e A_WS -e A_EMAIL -e A_PW -e B_WS -e B_EMAIL -e B_PW \
  api python - < scripts/p3_demo.py
