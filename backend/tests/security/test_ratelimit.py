"""Rate limiter core: limit, reset, isolation, hashing, failure paths. The clock is injected."""

from __future__ import annotations

import logging
import threading

import pytest

from app.security.ratelimit import (
    SCOPE_API_KEY,
    SCOPE_LOGIN_IP,
    SCOPE_REFRESH_IP,
    SCOPE_USER,
    RateLimiter,
    RateLimitUnavailable,
    bucket_key,
    derive_key,
)

SECRET = "unit-test-secret-key-0000000000000000"


class MemoryStore:
    """An atomic counter like the database's ON CONFLICT upsert."""

    def __init__(self) -> None:
        self.counts: dict[tuple[str, int], int] = {}
        self.lock = threading.Lock()

    def hit(self, bucket: str, window_start: int) -> int:
        with self.lock:
            self.counts[(bucket, window_start)] = self.counts.get((bucket, window_start), 0) + 1
            return self.counts[(bucket, window_start)]

    def purge(self, older_than: int) -> int:
        with self.lock:
            old = [k for k in self.counts if k[1] < older_than]
            for key in old:
                del self.counts[key]
            return len(old)


class BrokenStore:
    def hit(self, bucket: str, window_start: int) -> int:
        raise ConnectionError("counter database is down")

    def purge(self, older_than: int) -> int:
        raise ConnectionError("counter database is down")


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def limiter(store=None, clock=None) -> tuple[RateLimiter, MemoryStore, Clock]:
    store = store if store is not None else MemoryStore()
    clock = clock or Clock(1_800_000_020.0)  # 20 seconds into a minute (1_800_000_000 % 60 == 0)
    return RateLimiter(store, SECRET, clock), store, clock


# --- happy path: limit and reset ---


def test_requests_up_to_the_limit_pass_and_the_next_is_refused():
    rl, _store, _clock = limiter()
    results = [rl.check(SCOPE_USER, "u1", 5).allowed for _ in range(8)]
    assert results == [True] * 5 + [False] * 3


def test_decision_reports_count_limit_and_retry_after():
    rl, _s, _c = limiter()
    first = rl.check(SCOPE_USER, "u1", 2)
    assert (first.count, first.limit, first.degraded) == (1, 2, False)
    rl.check(SCOPE_USER, "u1", 2)
    third = rl.check(SCOPE_USER, "u1", 2)
    assert third.allowed is False
    assert third.retry_after == 40  # 20 s into a 60 s window


def test_the_allowance_comes_back_in_the_next_window():
    rl, _s, clock = limiter()
    for _ in range(3):
        rl.check(SCOPE_USER, "u1", 3)
    assert rl.check(SCOPE_USER, "u1", 3).allowed is False
    clock.now += 40  # exactly the next window
    assert rl.check(SCOPE_USER, "u1", 3).allowed is True


def test_retry_after_is_never_less_than_one_second():
    clock = Clock(1_800_000_059.9)
    rl, _s, _c = limiter(clock=clock)
    assert rl.check(SCOPE_USER, "u", 1).retry_after == 1


def test_fixed_windows_allow_a_two_times_burst_at_the_boundary():
    """Documented limit: `limit` at the end of one window plus `limit` at the start of the next."""
    clock = Clock(1_800_000_059.0)
    rl, _s, _c = limiter(clock=clock)
    first = [rl.check(SCOPE_USER, "u", 3).allowed for _ in range(3)]
    clock.now += 2  # the next window has begun
    second = [rl.check(SCOPE_USER, "u", 3).allowed for _ in range(3)]
    assert all(first) and all(second)


# --- isolation ---


def test_each_identifier_has_its_own_allowance():
    rl, _s, _c = limiter()
    for _ in range(3):
        rl.check(SCOPE_USER, "alice", 3)
    assert rl.check(SCOPE_USER, "alice", 3).allowed is False
    assert rl.check(SCOPE_USER, "bob", 3).allowed is True


def test_each_scope_has_its_own_allowance():
    rl, _s, _c = limiter()
    for _ in range(3):
        rl.check(SCOPE_LOGIN_IP, "203.0.113.7", 3)
    assert rl.check(SCOPE_LOGIN_IP, "203.0.113.7", 3).allowed is False
    assert rl.check(SCOPE_REFRESH_IP, "203.0.113.7", 3).allowed is True
    assert rl.check(SCOPE_USER, "203.0.113.7", 3).allowed is True


# --- what is stored ---


def test_only_hashes_are_stored_never_the_raw_identifier():
    rl, store, _c = limiter()
    for identifier in ("203.0.113.7", "user-1234", "key-abcd", "token-xyz"):
        rl.check(SCOPE_USER, identifier, 5)
    stored = " ".join(bucket for bucket, _ in store.counts)
    for identifier in ("203.0.113.7", "user-1234", "key-abcd", "token-xyz"):
        assert identifier not in stored
    hex_digits = set("0123456789abcdef")
    assert all(len(bucket) == 64 and set(bucket) <= hex_digits for bucket, _ in store.counts)


def test_the_bucket_key_uses_a_derived_key_not_secret_key_itself():
    derived = derive_key(SECRET)
    assert derived != SECRET.encode()
    assert len(derived) == 32
    assert bucket_key(derived, "user", "x") != bucket_key(SECRET.encode(), "user", "x")
    assert bucket_key(derived, "user", "x") == bucket_key(derived, "user", "x")  # stable
    assert bucket_key(derive_key("another-secret-key-0000000000000000000"), "user", "x") != (
        bucket_key(derived, "user", "x")
    )  # a different secret gives different buckets (so they cannot be precomputed)


def test_scope_and_identifier_cannot_be_confused():
    derived = derive_key(SECRET)
    assert bucket_key(derived, "ab", "c") != bucket_key(derived, "a", "bc")


# --- concurrency ---


def test_many_parallel_requests_never_exceed_the_limit():
    rl, _s, _c = limiter()
    allowed = []
    barrier = threading.Barrier(50)

    def worker() -> None:
        barrier.wait()
        for _ in range(4):
            allowed.append(rl.check(SCOPE_API_KEY, "k1", 100).allowed)

    threads = [threading.Thread(target=worker) for _ in range(50)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(allowed) == 200
    assert sum(allowed) == 100  # exactly the limit, not one more


# --- failure paths ---


@pytest.mark.parametrize("scope", [SCOPE_LOGIN_IP, SCOPE_REFRESH_IP])
def test_login_and_refresh_fail_closed_when_the_counter_store_is_down(scope):
    rl, _s, _c = limiter(store=BrokenStore())
    with pytest.raises(RateLimitUnavailable):
        rl.check(scope, "203.0.113.7", 20)


@pytest.mark.parametrize("scope", [SCOPE_USER, SCOPE_API_KEY])
def test_other_scopes_fail_open_when_the_counter_store_is_down(scope):
    rl, _s, _c = limiter(store=BrokenStore())
    decision = rl.check(scope, "u1", 300)
    assert decision.allowed is True
    assert decision.degraded is True


def test_the_policy_can_be_overridden_per_call():
    rl, _s, _c = limiter(store=BrokenStore())
    with pytest.raises(RateLimitUnavailable):
        rl.check(SCOPE_USER, "u", 5, fail_closed=True)
    assert rl.check(SCOPE_LOGIN_IP, "ip", 5, fail_closed=False).allowed is True


def test_failures_are_logged_without_the_identifier_or_any_key():
    records: list[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    logger = logging.getLogger("app.security.ratelimit")
    handler = Capture()
    logger.addHandler(handler)
    try:
        rl, _s, _c = limiter(store=BrokenStore())
        rl.check(SCOPE_USER, "secret-identifier-203.0.113.7", 5)
        with pytest.raises(RateLimitUnavailable):
            rl.check(SCOPE_LOGIN_IP, "secret-identifier-203.0.113.7", 5)
    finally:
        logger.removeHandler(handler)
    assert len(records) == 2
    assert {r.fail_closed for r in records} == {True, False}
    text = " ".join(str(vars(r)) for r in records)
    assert "secret-identifier" not in text
    assert "203.0.113.7" not in text


def test_a_broken_store_after_a_working_one_recovers_when_the_store_is_back():
    class Flaky(MemoryStore):
        broken = True

        def hit(self, bucket: str, window_start: int) -> int:
            if self.broken:
                raise ConnectionError("down")
            return super().hit(bucket, window_start)

    store = Flaky()
    rl, _s, _c = limiter(store=store)
    assert rl.check(SCOPE_USER, "u", 1).degraded is True
    store.broken = False
    assert rl.check(SCOPE_USER, "u", 1).allowed is True
    assert rl.check(SCOPE_USER, "u", 1).allowed is False


# --- cleanup ---


def test_cleanup_purges_old_windows_only():
    clock = Clock(1_800_000_000.0)
    rl, store, _c = limiter(clock=clock)
    rl.check(SCOPE_USER, "old", 5)
    clock.now += 7200  # two hours later
    rl.check(SCOPE_USER, "new", 5)
    assert len(store.counts) == 2
    assert rl.cleanup() == 1
    assert len(store.counts) == 1


def test_cleanup_failure_is_swallowed_and_reported_as_zero():
    rl, _s, _c = limiter(store=BrokenStore())
    assert rl.cleanup() == 0
