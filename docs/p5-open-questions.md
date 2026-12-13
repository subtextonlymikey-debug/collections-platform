# P5: decisions

Recorded for the PR description. Change any of them with a one-line edit.

1. **Raw IP in the audit log.** Kept in `audit_log.ip` only (forensic value). Rate limits, logs and
   Sentry never contain raw IPs. Truncating or hashing it is a one-line change in
   `build_audit_context`. A retention period for audit rows belongs in a later task.
2. **Error shape.** P3's: `{"error": {"code", "message"}}`. P5's own errors (413, 415, 429, 503,
   422) use it too, from one function. The request id is in the `X-Request-ID` header.
3. **API-key header.** CORS allows `Authorization, Content-Type, If-Match, X-Request-ID`. Browsers
   should not hold API keys, so `X-API-Key` is left out.
4. **Login when the counter store is down: 503** (fail closed). Everything else fails open.
5. **Migration number: `0012_security_layer`** (after `0011_tenant_config`); the table list test
   and the CI table count (17) include `rate_limit_counters`.
6. **Uvicorn access log** is silenced and the request log has no IP. If that changes, client IPs
   would reach the logs.
7. **Audit redaction of `logo`:** bytes under ANY key are replaced by their size; the key `logo`
   holding a dict is P4's size/type metadata and is kept.
