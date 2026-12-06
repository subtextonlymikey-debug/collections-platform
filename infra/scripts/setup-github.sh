#!/usr/bin/env bash
# One-time GitHub configuration: branch protection, merge rules and deployment environments.
# Run it once after the repository exists, as a repo admin, with the GitHub CLI logged in.
#
#   gh auth login
#   REPO=your-org/your-repo REVIEWERS="alice" REQUIRED_APPROVALS=0 ./infra/scripts/setup-github.sh
#
# REPO               owner/name of the repository
# REVIEWERS          comma-separated GitHub usernames who may APPROVE production deploys
# REQUIRED_APPROVALS approving reviews needed to merge a PR (default 0). Reviewer rule:
#                      0 = one maintainer (a PR and green CI are still mandatory, admins included)
#                      1 = two or more developers (the author can never approve their own PR)
#                    Details: CONTRIBUTING.md, section "Reviews".
#
# Notes: branch protection and environment reviewers on PRIVATE repositories need a paid
# GitHub plan (Pro/Team/Enterprise). On the free plan they only work for public repositories.
# The script stops with a clear message if the plan does not allow it, and at the end it reads
# the protection back from GitHub and fails if it is not what this script intended.
set -Eeuo pipefail

: "${REPO:?Set REPO=owner/name}"
: "${REVIEWERS:?Set REVIEWERS=user1,user2 (can approve production deploys)}"

REQUIRED_APPROVALS="${REQUIRED_APPROVALS:-0}"
case "$REQUIRED_APPROVALS" in
  0|1|2) ;;
  *) echo "ERROR: REQUIRED_APPROVALS must be 0, 1 or 2 (got '${REQUIRED_APPROVALS}')." >&2; exit 1 ;;
esac

# These names must match the job names in .github/workflows/ci.yml.
CHECKS='["secret-scan","backend","web","infra","agent","docker"]'

plan_hint() {
  cat >&2 <<HINT

GitHub refused this because of the repository plan. Branch protection and environment
reviewers on a PRIVATE repository need GitHub Pro, Team or Enterprise. Either upgrade the
account/organisation, or make ${REPO} public. Nothing is protected until this succeeds.
HINT
}

protect_branch() {
  local branch="$1" payload output
  echo "==> Protecting ${branch} (required approvals: ${REQUIRED_APPROVALS}, admins included)"
  payload="$(cat <<JSON
{
  "required_status_checks": { "strict": true, "contexts": ${CHECKS} },
  "enforce_admins": true,
  "required_pull_request_reviews": {
    "required_approving_review_count": ${REQUIRED_APPROVALS},
    "dismiss_stale_reviews": true,
    "require_code_owner_reviews": false
  },
  "restrictions": null,
  "required_linear_history": false,
  "allow_force_pushes": false,
  "allow_deletions": false,
  "required_conversation_resolution": true
}
JSON
)"
  if ! output="$(printf '%s' "$payload" \
    | gh api --method PUT "repos/${REPO}/branches/${branch}/protection" --input - 2>&1)"; then
    echo "$output" >&2
    if printf '%s' "$output" | grep -qiE 'upgrade|not available|403'; then plan_hint; fi
    exit 1
  fi
}

# Read the protection back from GitHub and fail unless it is what we intended.
verify_branch() {
  local branch="$1"
  gh api "repos/${REPO}/branches/${branch}/protection" | python3 -c '
import json, sys
branch, approvals, checks = sys.argv[1], int(sys.argv[2]), set(json.loads(sys.argv[3]))
data = json.load(sys.stdin)
problems = []
if not data.get("enforce_admins", {}).get("enabled"):
    problems.append("enforce_admins is off (admins could bypass the rules)")
missing = checks - set(data.get("required_status_checks", {}).get("contexts", []))
if missing:
    problems.append("required checks missing: " + ", ".join(sorted(missing)))
reviews = data.get("required_pull_request_reviews")
if reviews is None:
    problems.append("pull requests are not required")
elif reviews.get("required_approving_review_count", 0) != approvals:
    problems.append("approving reviews is %s, expected %s"
                    % (reviews.get("required_approving_review_count"), approvals))
if data.get("allow_force_pushes", {}).get("enabled"):
    problems.append("force pushes are allowed")
if problems:
    print("VERIFY FAILED for %s: %s" % (branch, "; ".join(problems)), file=sys.stderr)
    sys.exit(1)
print("verified %s: PR required, %d approval(s), checks %s, admins included"
      % (branch, approvals, ", ".join(sorted(checks))))
' "$branch" "$REQUIRED_APPROVALS" "$CHECKS"
}

echo "==> Ensuring the develop branch exists"
if ! gh api "repos/${REPO}/branches/develop" >/dev/null 2>&1; then
  default_branch="$(gh api "repos/${REPO}" --jq .default_branch)"
  sha="$(gh api "repos/${REPO}/git/ref/heads/${default_branch}" --jq .object.sha)"
  gh api --method POST "repos/${REPO}/git/refs" -f ref=refs/heads/develop -f sha="${sha}" >/dev/null
fi

protect_branch main
protect_branch develop
verify_branch main
verify_branch develop

echo "==> Repository settings (delete merged branches, allow auto-merge)"
gh api --method PATCH "repos/${REPO}" \
  -F delete_branch_on_merge=true -F allow_auto_merge=true >/dev/null

reviewer_json="[]"
IFS=',' read -ra users <<< "${REVIEWERS}"
for user in "${users[@]}"; do
  id="$(gh api "users/${user// /}" --jq .id)"
  reviewer_json="$(printf '%s' "$reviewer_json" | python3 -c \
    "import json,sys; a=json.load(sys.stdin); a.append({'type':'User','id':int('${id}')}); print(json.dumps(a))")"
done

echo "==> Environment: staging (no approval, deploys automatically)"
gh api --method PUT "repos/${REPO}/environments/staging" --input - >/dev/null <<JSON
{ "deployment_branch_policy": { "protected_branches": false, "custom_branch_policies": true } }
JSON
gh api --method POST "repos/${REPO}/environments/staging/deployment-branch-policies" \
  -f name=develop >/dev/null 2>&1 || true

echo "==> Environment: production (manual approval, main only)"
gh api --method PUT "repos/${REPO}/environments/production" --input - >/dev/null <<JSON
{
  "reviewers": ${reviewer_json},
  "prevent_self_review": false,
  "deployment_branch_policy": { "protected_branches": false, "custom_branch_policies": true }
}
JSON
gh api --method POST "repos/${REPO}/environments/production/deployment-branch-policies" \
  -f name=main >/dev/null 2>&1 || true

cat <<'DONE'

Done. Branch protection was applied and read back successfully. Next: prove it blocks a bad PR
with  REPO=... ./infra/scripts/prove-branch-protection.sh

Still to do by hand (secrets are never created by scripts):
  For EACH environment (Settings > Environments > staging / production) add:
    Secrets:    SSH_HOST, SSH_USER, SSH_PRIVATE_KEY, SSH_KNOWN_HOSTS
    Variables:  DEPLOY_PATH (e.g. /opt/app), APP_URL (e.g. https://staging.example.com)
  See infra/README.md for how to create the server, the deploy key and the server .env.
DONE
