#!/usr/bin/env bash
# Proves P3 is a layer: lists every file changed relative to a base ref and fails if one is outside
# the allowed set (new P3 files, plus the few plug-in files that must register P3).
#   ./scripts/check_p3_layering.sh develop        (default base: develop)
set -Eeuo pipefail
base="${1:-develop}"
status=0
while IFS=$'\t' read -r flag path; do
  case "$path" in
    backend/app/auth/*|backend/app/api/auth.py|backend/app/api/users.py|backend/app/api/api_keys.py|\
    backend/app/api/agent.py|backend/app/cli.py|backend/migrations/versions/2026*_auth_*|\
    backend/tests/test_auth_*|backend/tests/auth_support.py|docs/auth.md|scripts/p3_demo.*|\
    scripts/check_p3_layering.sh|docs/p3-replay.md)
      kind="new" ;;
    backend/app/config.py|backend/app/main.py|backend/app/models/__init__.py|\
    backend/requirements.txt|backend/requirements-dev.txt|docker-compose.yml|.env.example)
      kind="plug-in" ;;
    *) kind="NOT ALLOWED"; status=1 ;;
  esac
  if [ "$kind" = "new" ] && [ "$flag" != "A" ]; then kind="NOT ALLOWED (P3 file modified/deleted)"; status=1; fi
  printf '%-14s %s %s\n' "$kind" "$flag" "$path"
done < <(git diff --name-status --no-renames "$base"...HEAD)
echo
echo "Plug-in edits (added lines only expected):"
git diff --numstat "$base"...HEAD -- backend/app/config.py backend/app/main.py backend/app/models/__init__.py \
  backend/requirements.txt backend/requirements-dev.txt docker-compose.yml .env.example
exit "$status"
