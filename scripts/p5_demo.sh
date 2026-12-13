#!/usr/bin/env bash
# P5 demo: security headers, request limits, the audit trail with real client addresses,
# the startup isolation report, and rate limiting. Run it against a running stack:
#
#   BASE=http://localhost/api WORKSPACE=acme EMAIL=you@acme.in PASSWORD='...' \
#     ./scripts/p5_demo.sh | tee p5-transcript.txt
#
# The login burst is LAST: it uses a workspace that does not exist, so no real account is
# locked, but your IP address is then blocked for up to a minute (that is the proof).
set -u
BASE="${BASE:-http://localhost/api}"
: "${WORKSPACE:?set WORKSPACE}" "${EMAIL:?set EMAIL}" "${PASSWORD:?set PASSWORD}"
say() { printf '\n=== %s\n' "$*"; }

say "1. Security headers on a normal response"
curl -sS -D - -o /dev/null "$BASE/health" | grep -iE '^(HTTP|x-content-type|x-frame|referrer|strict-transport|cache-control|content-security|permissions-policy|x-request-id)'

say "2. Login, then who am I"
TOKEN=$(curl -sS -X POST "$BASE/auth/login" -H 'Content-Type: application/json' \
  -d "{\"workspace\":\"$WORKSPACE\",\"email\":\"$EMAIL\",\"password\":\"$PASSWORD\",\"client_type\":\"native\"}" \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])') || exit 1
echo "token received (${#TOKEN} chars)"

say "3. Tenant isolation report from the readiness probe (no table or role names)"
curl -sS "$BASE/health/ready"; echo

say "4. A body that is too large is refused before any work (413)"
head -c 300000 /dev/zero | curl -sS -o /dev/null -w 'status=%{http_code}\n' -X PUT "$BASE/company/logo" \
  -H 'Content-Type: image/png' -H "Authorization: Bearer $TOKEN" --data-binary @-

say "5. The wrong content type is refused (415)"
curl -sS -o /dev/null -w 'status=%{http_code}\n' -X POST "$BASE/auth/login" \
  -H 'Content-Type: text/plain' -d 'a=b'

say "6. An unknown field is refused and not echoed back (422)"
curl -sS -X POST "$BASE/auth/login" -H 'Content-Type: application/json' \
  -d '{"workspace":"x","email":"x@x.in","password":"x","surprise":"SECRET-MARKER"}'; echo

say "7. The audit trail: newest events, with the real client address"
curl -sS "$BASE/audit?limit=5" -H "Authorization: Bearer $TOKEN" \
  | python3 -c 'import sys,json
for e in json.load(sys.stdin)["items"]: print(e["created_at"], e["action"], "ip=%s" % e["ip"], "agent=%s" % (e["user_agent"] or "-")[:40])'

say "8. A forged X-Forwarded-For does not change the address that is recorded"
curl -sS -o /dev/null -X POST "$BASE/auth/login" -H 'Content-Type: application/json' \
  -H 'X-Forwarded-For: 6.6.6.6' \
  -d "{\"workspace\":\"$WORKSPACE\",\"email\":\"$EMAIL\",\"password\":\"$PASSWORD\",\"client_type\":\"native\"}"
curl -sS "$BASE/audit?limit=1&action=auth.login" -H "Authorization: Bearer $TOKEN" \
  | python3 -c 'import sys,json; e=json.load(sys.stdin)["items"][0]; print("recorded ip:", e["ip"], "(must not be 6.6.6.6)")'

say "9. Rate limiting: 30 failed logins for a workspace that does not exist"
for i in $(seq 1 30); do
  curl -sS -o /dev/null -w '%{http_code} ' -X POST "$BASE/auth/login" -H 'Content-Type: application/json' \
    -d '{"workspace":"demo-nobody","email":"a@b.in","password":"wrong-password-1"}'
done; echo
curl -sS -D - -o /dev/null -X POST "$BASE/auth/login" -H 'Content-Type: application/json' \
  -d '{"workspace":"demo-nobody","email":"a@b.in","password":"wrong-password-1"}' | grep -iE '^(HTTP|retry-after)'
