"""Background worker process (skeleton).

P1 only needs a process that starts with the same config, logging and Sentry as the API,
stays alive, reports health and shuts down cleanly. Job handling is added in later tasks;
the queue technology is intentionally not chosen here.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from pathlib import Path
from types import FrameType

from app.config import ConfigError, get_settings
from app.logging_config import configure_logging
from app.security.ratelimit import PostgresCounterStore, RateLimiter, build_counter_engine
from app.sentry_setup import init_sentry

# Container-local, non-secret file used only by the health check.
HEARTBEAT_FILE = Path("/tmp/worker-heartbeat")  # noqa: S108
HEARTBEAT_INTERVAL_SECONDS = 10
HEARTBEAT_MAX_AGE_SECONDS = 60
RATE_LIMIT_CLEANUP_INTERVAL_SECONDS = 600

logger = logging.getLogger("app.worker")


def heartbeat_is_fresh(
    path: Path = HEARTBEAT_FILE, max_age: float = HEARTBEAT_MAX_AGE_SECONDS
) -> bool:
    try:
        return (time.time() - path.stat().st_mtime) <= max_age
    except FileNotFoundError:
        return False


def run() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, "worker", settings.environment, settings.release_version)
    init_sentry(settings)

    stopping = False

    def request_stop(signum: int, _frame: FrameType | None) -> None:
        nonlocal stopping
        logger.info("shutdown signal received", extra={"signal": signum})
        stopping = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    limiter = RateLimiter(
        PostgresCounterStore(build_counter_engine(settings.app_database_url, "worker")),
        settings.secret_key.get_secret_value(),
        time.time,
    )
    next_cleanup = 0.0

    logger.info("worker started")
    while not stopping:
        HEARTBEAT_FILE.touch()
        if time.time() >= next_cleanup:
            limiter.cleanup()  # failure is logged inside and retried at the next interval
            next_cleanup = time.time() + RATE_LIMIT_CLEANUP_INTERVAL_SECONDS
        time.sleep(1)
        for _ in range(HEARTBEAT_INTERVAL_SECONDS - 1):
            if stopping:
                break
            time.sleep(1)
    logger.info("worker stopped")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Background worker")
    parser.add_argument("--healthcheck", action="store_true", help="exit 0 if worker is alive")
    args = parser.parse_args()

    if args.healthcheck:
        return 0 if heartbeat_is_fresh() else 1
    try:
        return run()
    except ConfigError as error:
        print(f"\n{error}\n", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
