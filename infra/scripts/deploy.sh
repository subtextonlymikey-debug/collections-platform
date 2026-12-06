#!/usr/bin/env bash
# Runs ON THE SERVER (called over SSH by .github/workflows/deploy.yml).
#
# Required in the environment: IMAGE_PREFIX, IMAGE_TAG
# Optional: GHCR_USER (+ registry token on stdin) to log in to ghcr.io before pulling.
#
# It pulls the images for IMAGE_TAG, starts the stack, waits for every health check and,
# if the new version does not become healthy, rolls back to the last good tag.
# NOTE: database migrations are NOT rolled back, so migrations must be backward compatible
# with the previous release (add before you remove).
set -Eeuo pipefail

cd "$(dirname "$0")/../.."

: "${IMAGE_PREFIX:?IMAGE_PREFIX is required}"
: "${IMAGE_TAG:?IMAGE_TAG is required}"

if [ ! -f .env ]; then
  echo "ERROR: $(pwd)/.env is missing. Create it from .env.example (see infra/README.md)." >&2
  exit 1
fi

if [ -n "${GHCR_USER:-}" ] && [ ! -t 0 ]; then
  if read -r registry_token && [ -n "$registry_token" ]; then
    printf '%s' "$registry_token" | docker login ghcr.io -u "$GHCR_USER" --password-stdin
  fi
  unset registry_token
fi

compose() {
  docker compose -f docker-compose.yml -f infra/docker-compose.deploy.yml "$@"
}

roll_out() {
  local tag="$1"
  echo "==> Deploying IMAGE_TAG=${tag}"
  # `&&` chain on purpose: this function runs inside `if`, where `set -e` is inactive.
  IMAGE_TAG="$tag" compose pull --quiet \
    && IMAGE_TAG="$tag" compose up -d --no-build --remove-orphans --wait --wait-timeout 240
}

previous_tag=""
if [ -f .last_good_tag ]; then
  previous_tag="$(cat .last_good_tag)"
fi

if roll_out "$IMAGE_TAG"; then
  echo "$IMAGE_TAG" > .last_good_tag
  compose ps
  docker image prune -f >/dev/null || true
  echo "==> Deploy OK (${IMAGE_TAG})"
  exit 0
fi

echo "==> Deploy FAILED for ${IMAGE_TAG}. Recent logs:" >&2
IMAGE_TAG="$IMAGE_TAG" compose logs --no-color --tail=100 >&2 || true

if [ -n "$previous_tag" ] && [ "$previous_tag" != "$IMAGE_TAG" ]; then
  echo "==> Rolling back to ${previous_tag}" >&2
  roll_out "$previous_tag" || echo "==> Rollback also failed; manual action needed." >&2
fi
exit 1
