#!/usr/bin/env bash
# One-time GitHub configuration: branch protection, merge rules and deployment environments.
# Run it once after the repository exists, as a repo admin, with the GitHub CLI logged in.
#
#   gh auth login
#   REPO=your-org/your-repo REVIEWERS="alice,bob" ./infra/scripts/setup-github.sh
#
# REPO       owner/name of the repository
# REVIEWERS  comma-separated GitHub usernames who may APPROVE production deploys
#
# Notes: branch protection and environment reviewers on PRIVATE repositories need a paid
# GitHub plan (Pro/Team/Enterprise). On the free plan they only work for public repositories.
set -Eeuo pipefail

: "${REPO:?Set REPO=owner/name}"
: "${REVIEWERS:?Set REVIEWERS=user1,user2 (can approve production deploys)}"

# These names must match the job names in .github/workflows/ci.yml.
CHECKS='["secret-scan","backend","web","agent","docker"]'

protect_branch() {
  local branch="$1"
  echo "==> Protecting ${branch}"
  gh api --method PUT "repos/${REPO}/branches/${branch}/protection" --input - <<JSON
{
  "required_status_checks": { "strict": true, "contexts": ${CHECKS} },
  "enforce_admins": true,
  "required_pull_request_reviews": {
    "required_approving_review_count": 1,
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
}

echo "==> Ensuring the develop branch exists"
if ! gh api "repos/${REPO}/branches/develop" >/dev/null 2>&1; then
  default_branch="$(gh api "repos/${REPO}" --jq .default_branch)"
  sha="$(gh api "repos/${REPO}/git/ref/heads/${default_branch}" --jq .object.sha)"
  gh api --method POST "repos/${REPO}/git/refs" -f ref=refs/heads/develop -f sha="${sha}" >/dev/null
fi

protect_branch main
protect_branch develop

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

Done. Still to do by hand (secrets are never created by scripts):
  For EACH environment (Settings > Environments > staging / production) add:
    Secrets:    SSH_HOST, SSH_USER, SSH_PRIVATE_KEY, SSH_KNOWN_HOSTS
    Variables:  DEPLOY_PATH (e.g. /opt/app), APP_URL (e.g. https://staging.example.com)
  See infra/README.md for how to create the server, the deploy key and the server .env.
DONE
