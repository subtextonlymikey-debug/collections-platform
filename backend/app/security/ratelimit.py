"""Rate limiting with PostgreSQL only (no Redis).

How it works
* Fixed one-minute windows. A request does ONE atomic statement
  ``INSERT ... ON CONFLICT (bucket_key, window_start) DO UPDATE SET hits = hits + 1
  RETURNING hits``.
  PostgreSQL serialises concurrent updates of the same row, so the returned counts are 1, 2, 3 ...
  exactly once each: no more than ``limit`` requests can ever see a count <= limit.
* The counter lives in an UNLOGGED table and is written on its OWN short autocommit connection,
  so a request that later fails and rolls back cannot undo its count.
* Keys are HMAC-SHA256 digests under a key derived from SECRET_KEY (a separate key, never the
  secret itself). Raw IPs, user ids, API-key ids and tokens are never stored.

LIMITS (also in docs/security.md)
* Fixed windows allow a burst of up to 2x the limit across a window boundary (limit requests at
  the end of one minute plus limit at the start of the next).
* UNLOGGED means the counters are emptied by a database crash and are not replicated: after a
  crash everyone gets a fresh allowance. Acceptable for abuse control; not for billing.
* Changing SECRET_KEY changes every bucket key (counters restart); the old rows are purged.

Failure policy (decided by the caller through ``fail_closed``): if the counter database is
unavailable, login and refresh FAIL CLOSED (refused), everything else FAILS OPEN (allowed). Both
are logged; the log never contains the key or the identifier.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

WINDOW_SECONDS = 60
RETENTION_SECONDS = 3600  # old windows are kept this long, then purged by the worker

logger = logging.getLogger("app.security.ratelimit")

# Scopes. Each has its own bucket space, so a login flood never uses up a user's allowance.
SCOPE_LOGIN_IP = "login_ip"
SCOPE_REFRESH_IP = "refresh_ip"
SCOPE_USER = "user"
SCOPE_API_KEY = "api_key"
FAIL_CLOSED_SCOPES = frozenset({SCOPE_LOGIN_IP, SCOPE_REFRESH_IP})


class CounterStore(Protocol):
    def hit(self, bucket_key: str, window_start: int) -> int:
        """Count one request in this bucket and window; return the new total."""

    def purge(self, older_than: int) -> int:
        """Delete windows that started before ``older_than`` (epoch seconds)."""


class RateLimitUnavailable(Exception):
    """The counter store failed and the scope is fail-closed."""


@dataclass(frozen=True)
class Decision:
    allowed: bool
    count: int          # requests seen in this window including this one (0 if degraded)
    limit: int
    retry_after: int    # seconds until the window resets (1 or more)
    degraded: bool = False  # True when the store failed and the request was let through


def derive_key(secret_key: str) -> bytes:
    """A key used ONLY for rate-limit buckets, derived from SECRET_KEY."""
    return hmac.new(secret_key.encode(), b"platform/ratelimit/v1", hashlib.sha256).digest()


def bucket_key(derived_key: bytes, scope: str, identifier: str) -> str:
    return hmac.new(derived_key, f"{scope}\x00{identifier}".encode(), hashlib.sha256).hexdigest()


class RateLimiter:
    def __init__(
        self,
        store: CounterStore,
        secret_key: str,
        clock: Callable[[], float],
        window_seconds: int = WINDOW_SECONDS,
    ) -> None:
        self._store = store
        self._key = derive_key(secret_key)
        self._clock = clock  # injected: tests never sleep
        self._window = window_seconds

    def check(
        self, scope: str, identifier: str, limit: int, *, fail_closed: bool | None = None
    ) -> Decision:
        """Count this request. ``fail_closed`` defaults to the policy for the scope."""
        closed = scope in FAIL_CLOSED_SCOPES if fail_closed is None else fail_closed
        now = self._clock()
        window_start = int(now // self._window) * self._window
        retry_after = max(1, math.ceil(window_start + self._window - now))
        try:
            count = self._store.hit(bucket_key(self._key, scope, identifier), window_start)
        except Exception:
            logger.warning(
                "rate limit store unavailable",
                extra={"scope": scope, "fail_closed": closed},
                exc_info=True,
            )
            if closed:
                raise RateLimitUnavailable(scope) from None
            return Decision(True, 0, limit, retry_after, degraded=True)
        return Decision(count <= limit, count, limit, retry_after)

    def cleanup(self) -> int:
        """Purge old windows. Failure is logged and returns 0 (the next run tries again)."""
        try:
            return self._store.purge(int(self._clock()) - RETENTION_SECONDS)
        except Exception:
            logger.warning("rate limit cleanup failed", exc_info=True)
            return 0


class PostgresCounterStore:
    """The production store. ``engine`` must be an AUTOCOMMIT engine (see ``build_counter_engine``)
    so every call commits immediately on its own connection."""

    _HIT = (
        "INSERT INTO rate_limit_counters (bucket_key, window_start, hits) "
        "VALUES (:bucket, :window, 1) "
        "ON CONFLICT (bucket_key, window_start) "
        "DO UPDATE SET hits = rate_limit_counters.hits + 1 RETURNING hits"
    )
    _PURGE = "DELETE FROM rate_limit_counters WHERE window_start < :older_than"

    def __init__(self, engine) -> None:  # noqa: ANN001 - SQLAlchemy Engine
        self._engine = engine

    def hit(self, bucket_key: str, window_start: int) -> int:
        from sqlalchemy import text

        with self._engine.connect() as connection:
            return connection.execute(
                text(self._HIT), {"bucket": bucket_key, "window": window_start}
            ).scalar_one()

    def purge(self, older_than: int) -> int:
        from sqlalchemy import text

        with self._engine.connect() as connection:
            return connection.execute(text(self._PURGE), {"older_than": older_than}).rowcount


def build_counter_engine(url: str, application_name: str):  # noqa: ANN201
    """A small, separate pool: autocommit, short timeouts, so a slow counter database cannot
    hold up requests for long (a failure is handled by the fail-open / fail-closed policy)."""
    from sqlalchemy import create_engine

    return create_engine(
        url,
        isolation_level="AUTOCOMMIT",
        pool_size=5,
        max_overflow=5,
        pool_timeout=1,
        pool_pre_ping=True,
        connect_args={
            "connect_timeout": 2,
            "options": "-c timezone=UTC -c statement_timeout=1000 -c lock_timeout=500",
            "application_name": f"{application_name}-ratelimit",
        },
    )
