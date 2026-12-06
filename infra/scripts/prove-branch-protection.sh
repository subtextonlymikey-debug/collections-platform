#!/usr/bin/env bash
# Proves that branch protection really blocks a bad pull request.
#
#   REPO=your-org/your-repo ./infra/scripts/prove-branch-protection.sh
#
# It opens a PR into develop that contains a deliberate lint error (an unused import), waits
# for CI to fail, and shows that GitHub refuses to merge it. The merge is only attempted when
# GitHub already reports the PR as BLOCKED, so a broken protection can never put the bad file
# into develop. The PR is closed and its branch deleted at the end. Keep the printed PR link
# and the output as proof.
set -Eeuo pipefail

: "${REPO:?Set REPO=owner/name}"
BASE="${BASE:-develop}"
BRANCH="probe/deliberate-lint-error-$(date +%s)"
FILE="backend/app/lint_probe.py"
PR=""

cleanup() {
  if [ -n "$PR" ]; then gh pr close "$PR" --repo "$REPO" --delete-branch >/dev/null 2>&1 || true; fi
  gh api --method DELETE "repos/${REPO}/git/refs/heads/${BRANCH}" >/dev/null 2>&1 || true
}
trap cleanup EXIT

sha="$(gh api "repos/${REPO}/git/ref/heads/${BASE}" --jq .object.sha)"
gh api --method POST "repos/${REPO}/git/refs" -f ref="refs/heads/${BRANCH}" -f sha="$sha" >/dev/null

# `import os` that is never used: ruff rule F401, so the `backend` CI job must fail.
content="$(printf 'import os\n' | base64 | tr -d '\n')"
gh api --method PUT "repos/${REPO}/contents/${FILE}" \
  -f message="test: deliberate lint error (branch protection probe)" \
  -f content="$content" -f branch="$BRANCH" >/dev/null

url="$(gh pr create --repo "$REPO" --base "$BASE" --head "$BRANCH" \
  --title "PROBE: deliberate lint error (must NOT be mergeable)" \
  --body "Opened by prove-branch-protection.sh. This PR must stay blocked. It is closed automatically.")"
PR="${url##*/}"
echo "PR: ${url}"

echo "==> Waiting for CI (up to 20 minutes)"
for _ in $(seq 1 80); do
  checks="$(gh pr checks "$PR" --repo "$REPO" 2>&1 || true)"
  # Keep waiting while checks are running, and while GitHub has not registered any yet.
  if ! printf '%s' "$checks" | grep -qiE 'no checks reported|\bpending\b|\bqueued\b|\bin_progress\b'; then
    break
  fi
  sleep 15
done
echo "$checks"
printf '%s' "$checks" | grep -qE '\bfail\b' \
  || { echo "ERROR: expected the backend job to fail on the lint error, but nothing failed." >&2; exit 1; }

state="$(gh pr view "$PR" --repo "$REPO" --json mergeStateStatus --jq .mergeStateStatus)"
echo "==> GitHub reports mergeStateStatus: ${state}"
if [ "$state" != "BLOCKED" ]; then
  echo "FAIL: the PR is not BLOCKED, so branch protection is NOT effective. Merge was not attempted." >&2
  exit 1
fi

echo "==> Attempting to merge anyway (this must be refused)"
if output="$(gh pr merge "$PR" --repo "$REPO" --squash 2>&1)"; then
  echo "FAIL: GitHub merged the PR. Branch protection is NOT effective." >&2
  exit 1
fi
echo "$output"
echo
echo "PROOF OK: the PR with a lint error cannot be merged: ${url}"
