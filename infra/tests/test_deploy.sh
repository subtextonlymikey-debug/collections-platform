#!/usr/bin/env bash
# Tests for infra/scripts/deploy.sh using a fake `docker`. Needs only bash; run in CI (job
# "infra") and locally with:  bash infra/tests/test_deploy.sh
set -Eeuo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
FAILS=0

pass() { echo "PASS: $1"; }
fail() { echo "FAIL: $1"; FAILS=$((FAILS + 1)); }
check() { # check "description" command...
  local what="$1"; shift
  if "$@" >/dev/null 2>&1; then pass "$what"; else fail "$what"; fi
}

# --- fake docker: logs every call; `up` fails when IMAGE_TAG == $FAIL_TAG --------------------
mkdir -p "$WORK/bin"
cat > "$WORK/bin/docker" <<'FAKE'
#!/usr/bin/env bash
echo "docker $* | cwd=$PWD tag=${IMAGE_TAG:-}" >> "$FAKE_DOCKER_LOG"
for arg in "$@"; do
  if [ "$arg" = "up" ] && [ -n "${FAIL_TAG:-}" ] && [ "${IMAGE_TAG:-}" = "$FAIL_TAG" ]; then exit 1; fi
done
exit 0
FAKE
chmod +x "$WORK/bin/docker"
export PATH="$WORK/bin:$PATH"
export FAKE_DOCKER_LOG="$WORK/docker.log"
export IMAGE_PREFIX="ghcr.io/acme/app"

new_server() { # new_server <dir>  -> a DEPLOY_PATH with a valid .env
  mkdir -p "$1/releases"
  printf 'COMPOSE_PROJECT_NAME=app\nENVIRONMENT=staging\n' > "$1/.env"
}

new_release() { # new_release <deploy_path> <release_id> -> a fresh release folder
  local dir="$1/releases/$2"
  mkdir -p "$dir/infra/scripts"
  cp "$REPO_ROOT/infra/scripts/deploy.sh" "$dir/infra/scripts/deploy.sh"
  : > "$dir/docker-compose.yml"
  : > "$dir/infra/docker-compose.deploy.yml"
  echo "$dir"
}

run_deploy() { # run_deploy <release_dir> <tag>
  (cd "$1" && IMAGE_TAG="$2" bash infra/scripts/deploy.sh </dev/null)
}

# --- 1. five healthy deploys: current moves, only the last 3 releases remain ------------------
S="$WORK/server1"; new_server "$S"
for i in 1 2 3 4 5; do
  dir="$(new_release "$S" "r$i")"
  echo "stale-$i" > "$dir/only-in-release-$i.txt"
  run_deploy "$dir" "tag$i" >/dev/null
  sleep 0.1
done
check "current points to the newest release" test "$(readlink -f "$S/current")" = "$(readlink -f "$S/releases/r5")"
check "only the last 3 releases are kept" test "$(ls -1 "$S/releases" | wc -l)" -eq 3
check "kept releases are r3 r4 r5" test "$(ls -1 "$S/releases" | tr '\n' ' ')" = "r3 r4 r5 "
check "last good tag is recorded" test "$(cat "$S/.last_good_tag")" = "tag5"
check "files from older releases are not in the current release" test ! -e "$S/current/only-in-release-3.txt"
check "current release has its own file" test -f "$S/current/only-in-release-5.txt"
check "shared .env is linked into the release" test "$(readlink -f "$S/current/.env")" = "$(readlink -f "$S/.env")"

# --- 2. unhealthy deploy: current and last good tag stay, rollback uses the current release ----
: > "$FAKE_DOCKER_LOG"
dir="$(new_release "$S" "r6")"
if FAIL_TAG="tag6" run_deploy "$dir" "tag6" >/dev/null 2>&1; then fail "failed deploy exits non-zero"; else pass "failed deploy exits non-zero"; fi
check "current is unchanged after a failed deploy" test "$(readlink -f "$S/current")" = "$(readlink -f "$S/releases/r5")"
check "last good tag is unchanged after a failed deploy" test "$(cat "$S/.last_good_tag")" = "tag5"
check "rollback to the previous tag was attempted" grep -q "up .*| cwd=.*current.* tag=tag5\|up .*| cwd=.*releases/r5 tag=tag5" "$FAKE_DOCKER_LOG"

# --- 3. a failed release does not use up one of the 3 slots ------------------------------------
sleep 0.1
dir="$(new_release "$S" "r7")"
run_deploy "$dir" "tag7" >/dev/null
check "failed release r6 was removed by the next good deploy" test ! -e "$S/releases/r6"
check "3 healthy releases are kept (r4 r5 r7)" test "$(ls -1 "$S/releases" | tr '\n' ' ')" = "r4 r5 r7 "

# --- 4. refuses to run without COMPOSE_PROJECT_NAME ---------------------------------------------
S2="$WORK/server2"; new_server "$S2"; echo "ENVIRONMENT=staging" > "$S2/.env"
dir="$(new_release "$S2" "r1")"
if run_deploy "$dir" "tag1" >/dev/null 2>&1; then fail "missing COMPOSE_PROJECT_NAME is rejected"; else pass "missing COMPOSE_PROJECT_NAME is rejected"; fi
check "nothing was deployed without COMPOSE_PROJECT_NAME" test ! -e "$S2/current"

# --- 5. refuses to run outside releases/<id> ---------------------------------------------------
mkdir -p "$WORK/flat/infra/scripts"; cp "$REPO_ROOT/infra/scripts/deploy.sh" "$WORK/flat/infra/scripts/"
if (cd "$WORK/flat" && IMAGE_TAG=x bash infra/scripts/deploy.sh </dev/null) >/dev/null 2>&1; then fail "runs only inside releases/<id>"; else pass "runs only inside releases/<id>"; fi

echo
if [ "$FAILS" -ne 0 ]; then echo "$FAILS check(s) failed"; exit 1; fi
echo "All deploy checks passed"
