"""The PostgreSQL counter store: atomic, independent of the request transaction, hashed keys."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from app.db import tenant_session
from app.security.ratelimit import (
    SCOPE_API_KEY,
    SCOPE_LOGIN_IP,
    SCOPE_USER,
    PostgresCounterStore,
    RateLimiter,
    RateLimitUnavailable,
    build_counter_engine,
)

SECRET = "database-test-secret-key-00000000000000"
NOW = 1_800_000_020.0  # a fixed moment: 20 s into a window


@pytest.fixture
def store(migrated_db):
    engine = build_counter_engine(migrated_db.app_url, "test")  # the RUNTIME role, autocommit
    yield PostgresCounterStore(engine)
    engine.dispose()


def limiter(store, now: float = NOW) -> RateLimiter:
    return RateLimiter(store, SECRET, lambda: now)


def rows(db) -> list[tuple]:
    with db.owner_engine.connect() as connection:
        return list(connection.execute(
            text("SELECT bucket_key, window_start, hits FROM rate_limit_counters")
        ))  # fmt: skip


def test_the_table_is_unlogged_and_has_no_tenant_column(migrated_db):
    with migrated_db.owner_engine.connect() as connection:
        persistence = connection.execute(
            text("SELECT relpersistence FROM pg_class WHERE relname = 'rate_limit_counters'")
        ).scalar_one()
        columns = {
            row[0]
            for row in connection.execute(
                text("SELECT column_name FROM information_schema.columns "
                     "WHERE table_name = 'rate_limit_counters'")
            )
        }
    assert persistence == "u"  # UNLOGGED
    assert "tenant_id" not in columns


def test_hits_count_up_per_bucket_and_window(store):
    assert [store.hit("bucket-a", 600) for _ in range(3)] == [1, 2, 3]
    assert store.hit("bucket-b", 600) == 1  # another bucket
    assert store.hit("bucket-a", 660) == 1  # the next window starts again


def test_a_limit_is_enforced_through_the_database(store):
    rl = limiter(store)
    results = [rl.check(SCOPE_USER, "user-limit-test", 5).allowed for _ in range(8)]
    assert results == [True] * 5 + [False] * 3


def test_parallel_requests_never_exceed_the_limit(store):
    """200 requests from 32 threads at once: counts are exactly 1..200 and exactly `limit` pass."""
    rl = limiter(store)
    limit = 50
    with ThreadPoolExecutor(max_workers=32) as pool:
        decisions = list(pool.map(
            lambda _: rl.check(SCOPE_API_KEY, "parallel-key", limit), range(200)
        ))  # fmt: skip
    assert sorted(d.count for d in decisions) == list(range(1, 201))  # no lost or duplicate count
    assert sum(d.allowed for d in decisions) == limit  # the limit is never exceeded, not even by 1


def test_a_request_that_fails_and_rolls_back_still_keeps_its_count(migrated_db, tenant_a, store):
    """The counter uses its own autocommit connection, so a failed request cannot undo it."""
    rl = limiter(store)
    with pytest.raises(RuntimeError):
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            session.execute(text("SELECT 1"))
            rl.check(SCOPE_LOGIN_IP, "rollback-test", 2)  # counted
            raise RuntimeError("the request fails and its transaction is rolled back")
    assert rl.check(SCOPE_LOGIN_IP, "rollback-test", 2).count == 2  # the first count survived


def test_only_hashes_are_stored(migrated_db, store):
    rl = limiter(store)
    rl.check(SCOPE_LOGIN_IP, "203.0.113.77", 5)
    rl.check(SCOPE_USER, "11111111-2222-3333-4444-555555555555", 5)
    stored = " ".join(str(row[0]) for row in rows(migrated_db))
    assert "203.0.113.77" not in stored
    assert "11111111-2222" not in stored


def test_purge_deletes_old_windows_only(migrated_db, store):
    store.hit("purge-old", 1000)
    store.hit("purge-new", 9_000_000_000)
    assert store.purge(2000) >= 1
    left = {row[0] for row in rows(migrated_db)}
    assert "purge-old" not in left
    assert "purge-new" in left


def test_the_limiter_cleanup_uses_the_retention_period(migrated_db, store):
    old = limiter(store, now=1_000_000.0)
    old.check(SCOPE_USER, "cleanup-user", 5)
    assert limiter(store, now=1_000_000.0 + 7200).cleanup() >= 1


def test_the_runtime_role_may_use_the_table_but_not_change_other_tables(migrated_db, store):
    store.hit("grant-test", 1)  # SELECT, INSERT, UPDATE through the runtime role works
    with migrated_db.app_engine.connect() as connection:
        with pytest.raises(Exception, match="must be owner|permission denied"):
            connection.execute(text("DROP TABLE rate_limit_counters"))


# --- failure paths: the counter database is unreachable ---


@pytest.fixture
def dead_store():
    engine = build_counter_engine("postgresql+psycopg://nobody:nopass@127.0.0.1:1/none", "test")
    yield PostgresCounterStore(engine)
    engine.dispose()


def test_login_fails_closed_when_the_counter_database_is_unreachable(dead_store):
    with pytest.raises(RateLimitUnavailable):
        limiter(dead_store).check(SCOPE_LOGIN_IP, "203.0.113.7", 20)


def test_other_routes_fail_open_when_the_counter_database_is_unreachable(dead_store):
    decision = limiter(dead_store).check(SCOPE_USER, "u", 300)
    assert decision.allowed is True
    assert decision.degraded is True


def test_the_counter_connection_has_short_timeouts(store):
    """A slow counter database must not be able to stall requests (checked as configuration, so
    the test itself never waits)."""
    with store._engine.connect() as connection:
        assert connection.execute(text("SHOW statement_timeout")).scalar_one() == "1s"
        assert connection.execute(text("SHOW lock_timeout")).scalar_one() == "500ms"
