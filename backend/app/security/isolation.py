"""Tenant isolation self-check: refuse to START with a configuration that cannot isolate tenants.

Checks, against the database the application will really use (the RUNTIME role):
1. the role is not a superuser and does not have BYPASSRLS (either would ignore every policy);
2. every table that has a ``tenant_id`` column has row level security ENABLED and FORCED and at
   least one policy. ``webhook_events`` is the one documented exception (its tenant is unknown
   until the event is matched; it is protected by grants instead).

In staging and production a failed check, or a check that cannot run, stops the process. In local
it is only a warning, so a developer can start before migrating. The result is shown in
/health/ready (booleans and a count only: table and role names go to the log, not to a public
endpoint).

LIMIT: this verifies configuration at start. It does not notice a policy that is changed while the
service runs (use database change auditing and the CI isolation tests for that), and it does not
read policy EXPRESSIONS: the tenant isolation tests do.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

logger = logging.getLogger("app.security.isolation")

# Tables with a tenant_id column that deliberately have no row level security.
EXEMPT_TABLES = frozenset({"webhook_events"})

ROLE_SQL = "SELECT rolsuper, rolbypassrls, current_user FROM pg_roles WHERE rolname = current_user"
TABLE_SQL = """
SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
       EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid) AS has_policy
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'public' AND c.relkind = 'r'
   AND EXISTS (SELECT 1 FROM pg_attribute a
                WHERE a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped)
 ORDER BY c.relname
"""


class IsolationCheckFailed(RuntimeError):
    """Raised at startup (staging, production) when tenants are not safely isolated."""


@dataclass(frozen=True)
class IsolationReport:
    ok: bool
    problems: list[str] = field(default_factory=list)
    tables_checked: int = 0

    def public(self) -> dict[str, object]:
        """What /health/ready may show: no table or role names."""
        return {
            "ok": self.ok,
            "problems": len(self.problems),
            "tables_checked": self.tables_checked,
        }


def check_isolation(engine) -> IsolationReport:  # noqa: ANN001 - SQLAlchemy Engine
    from sqlalchemy import text

    problems: list[str] = []
    with engine.connect() as connection:
        role = connection.execute(text(ROLE_SQL)).one_or_none()
        if role is None:
            problems.append("the current database role could not be read")
        else:
            if role.rolsuper:
                problems.append(f"role {role.current_user!r} is a superuser (ignores RLS)")
            if role.rolbypassrls:
                problems.append(f"role {role.current_user!r} has BYPASSRLS")
        tables = connection.execute(text(TABLE_SQL)).all()
    for name, enabled, forced, has_policy in tables:
        if name in EXEMPT_TABLES:
            continue
        if not enabled:
            problems.append(f"table {name!r} has a tenant_id but row level security is not enabled")
        elif not forced:
            problems.append(f"table {name!r} has row level security but it is not FORCED")
        if not has_policy:
            problems.append(f"table {name!r} has a tenant_id but no row level security policy")
    return IsolationReport(ok=not problems, problems=problems, tables_checked=len(tables))


def enforce_isolation(
    *,
    is_local: bool,
    checker: Callable[[], IsolationReport],
) -> IsolationReport | None:
    """Run ``checker``. Local: warn and carry on. Anywhere else: raise IsolationCheckFailed when
    the check fails OR cannot run (an unverifiable isolation is treated as unsafe)."""
    try:
        report = checker()
    except Exception as error:
        logger.error("tenant isolation check could not run", exc_info=True)
        if is_local:
            return None
        raise IsolationCheckFailed("the tenant isolation check could not run") from error
    if report.ok:
        logger.info("tenant isolation check passed", extra={"tables": report.tables_checked})
        return report
    for problem in report.problems:
        logger.error("tenant isolation problem: %s", problem)
    if is_local:
        logger.warning("tenant isolation check FAILED (allowed only because ENVIRONMENT=local)")
        return report
    raise IsolationCheckFailed(
        f"tenant isolation check failed with {len(report.problems)} problem(s); see the log"
    )
