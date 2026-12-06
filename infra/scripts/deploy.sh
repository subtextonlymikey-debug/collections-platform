#!/usr/bin/env bash
# Runs ON THE SERVER (called over SSH by .github/workflows/deploy.yml) from inside a fresh
# release folder:  $DEPLOY_PATH/releases/<release-id>/
#
# Server layout (DEPLOY_PATH, e.g. /opt/app):
#   .env                 the real environment file (created once by hand, never overwritten)
#   .last_good_tag       image tag of the last healthy deploy (written by this script)
#   releases/<id>/       one folder per deploy, extracted fresh: files deleted from the repo
#                        can never linger, because nothing is ever extracted over an old folder
#   current              symlink to the active release (switched only after a healthy deploy)
#
# Required in the environment: IMAGE_PREFIX, IMAGE_TAG
# Optional: GHCR_USER (+ registry token on stdin) to log in to ghcr.io before pulling;
#           KEEP_RELEASES (default 3).
#
# It pulls the images for IMAGE_TAG, starts the stack, waits for every health check and only
# then marks the release healthy, switches `current` and prunes old releases. If the new version is not healthy, it rolls
# back to the last good tag and leaves `current` where it was.
# NOTE: database migrations are NOT rolled back, so migrations must be backward compatible
# with the previous release (add before you remove). See CONTRIBUTING.md.
set -Eeuo pipefail

RELEASE_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
RELEASES_DIR="$(dirname "$RELEASE_DIR")"
BASE_DIR="$(dirname "$RELEASES_DIR")"
KEEP_RELEASES="${KEEP_RELEASES:-3}"

if [ "$(basename "$RELEASES_DIR")" != "releases" ]; then
  echo "ERROR: deploy.sh must run from \$DEPLOY_PATH/releases/<release-id>/ (found ${RELEASE_DIR})." >&2
  exit 1
fi

: "${IMAGE_PREFIX:?IMAGE_PREFIX is required}"
: "${IMAGE_TAG:?IMAGE_TAG is required}"

if [ ! -f "$BASE_DIR/.env" ]; then
  echo "ERROR: ${BASE_DIR}/.env is missing. Create it from .env.example (see infra/README.md)." >&2
  exit 1
fi

# Volumes and networks are named after the compose project. Without a fixed name the project
# would be named after the release folder, and every deploy would get an EMPTY database volume.
if ! grep -Eq '^COMPOSE_PROJECT_NAME=.+' "$BASE_DIR/.env"; then
  echo "ERROR: COMPOSE_PROJECT_NAME must be set in ${BASE_DIR}/.env (keeps data volumes stable across releases)." >&2
  exit 1
fi

# Every release uses the one shared .env.
ln -sfn "$BASE_DIR/.env" "$RELEASE_DIR/.env"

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

switch_current() {
  # Atomic: build the new link next to the old one, then rename over it.
  ln -sfn "releases/$(basename "$RELEASE_DIR")" "$BASE_DIR/current.new"
  mv -T "$BASE_DIR/current.new" "$BASE_DIR/current"
}

prune_releases() {
  # Keep the active release plus the newest healthy ones, KEEP_RELEASES in total. Releases
  # that never became healthy (no .deployed marker) are removed, so they never use a slot.
  local active dir kept=0
  active="$(readlink -f "$BASE_DIR/current")"
  while read -r dir; do
    dir="${dir%/}"
    if [ "$(readlink -f "$dir")" = "$active" ]; then
      kept=$((kept + 1))
      continue
    fi
    if [ -f "$dir/.deployed" ] && [ "$kept" -lt "$KEEP_RELEASES" ]; then
      kept=$((kept + 1))
      continue
    fi
    echo "==> Removing old release $(basename "$dir")"
    rm -rf -- "$dir"
  done < <(ls -1dt "$RELEASES_DIR"/*/ 2>/dev/null)
}

previous_tag=""
if [ -f "$BASE_DIR/.last_good_tag" ]; then
  previous_tag="$(cat "$BASE_DIR/.last_good_tag")"
fi

if roll_out "$IMAGE_TAG"; then
  echo "$IMAGE_TAG" > "$BASE_DIR/.last_good_tag"
  touch "$RELEASE_DIR/.deployed"
  switch_current
  compose ps
  prune_releases
  docker image prune -f >/dev/null || true
  echo "==> Deploy OK (${IMAGE_TAG}, release $(basename "$RELEASE_DIR"))"
  exit 0
fi

echo "==> Deploy FAILED for ${IMAGE_TAG}. Recent logs:" >&2
IMAGE_TAG="$IMAGE_TAG" compose logs --no-color --tail=100 >&2 || true

if [ -n "$previous_tag" ] && [ "$previous_tag" != "$IMAGE_TAG" ]; then
  echo "==> Rolling back to ${previous_tag}" >&2
  # Roll back using the files of the release that is still `current`, not the failed one.
  if [ -d "$BASE_DIR/current" ]; then
    (cd "$BASE_DIR/current" && roll_out "$previous_tag") \
      || echo "==> Rollback also failed; manual action needed." >&2
  else
    roll_out "$previous_tag" || echo "==> Rollback also failed; manual action needed." >&2
  fi
fi
echo "==> The failed release folder ${RELEASE_DIR} is kept for inspection and removed by the next successful deploy." >&2
exit 1
