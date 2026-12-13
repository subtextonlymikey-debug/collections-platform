#!/usr/bin/env bash
# P4 proof: prints a transcript of the company profile, settings, holidays and logo endpoints,
# safe concurrent edits (412/428), roles, isolation between tenants, and a suspended tenant.
#
#   cp .env.example .env && docker compose up --build -d     # wait until healthy
#   ./scripts/p4_demo.sh | tee p4-transcript.txt
#
# Needs only Docker. It creates two throw-away tenants with the OPERATOR tool (the one-shot
# migrate container, which holds the owner database role; the passwords are random and printed
# nowhere), runs the demo in the api container, suspends and re-activates one tenant.
set -Eeuo pipefail
cd "$(dirname "$0")/.."

suffix="$(date +%s)${RANDOM}"
export A_WS="demo-a-${suffix}" B_WS="demo-b-${suffix}"
export A_EMAIL="owner@${A_WS}.invalid" B_EMAIL="owner@${B_WS}.invalid"
export A_PW="Demo-Owner-${suffix}-Aa1" B_PW="Demo-Owner-${suffix}-Bb2"

operator() { docker compose run --rm -T migrate python -m app.cli "$@"; }
demo() {
  STAGE="$1" docker compose exec -T \
    -e STAGE -e A_WS -e A_EMAIL -e A_PW -e B_WS -e B_EMAIL -e B_PW \
    api python - < scripts/p4_demo.py
}

echo "=== services"
docker compose ps
echo
echo "=== alembic upgrade head"
docker compose run --rm -T migrate alembic upgrade head
echo
echo "=== alembic check (models and migrations must agree)"
docker compose run --rm -T migrate alembic check
echo
echo "=== create two tenants with the operator tool"
printf '%s\n' "$A_PW" | operator create-tenant --slug "$A_WS" --name "Demo A ${suffix}" \
  --owner-email "$A_EMAIL" --password-stdin
printf '%s\n' "$B_PW" | operator create-tenant --slug "$B_WS" --name "Demo B ${suffix}" \
  --owner-email "$B_EMAIL" --password-stdin
echo
echo "=== stage 1: profile, settings, holidays, logo, roles, isolation"
demo 1
echo
echo "=== operator suspends tenant A"
operator suspend-tenant --slug "$A_WS"
echo
echo "=== stage 2: a suspended tenant is refused at once"
demo 2
echo
echo "=== operator activates tenant A again"
operator activate-tenant --slug "$A_WS"
echo
echo "=== stage 3: access is back"
demo 3
