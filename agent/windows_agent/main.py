"""Windows agent entry point (skeleton: config, logging, Sentry and a backend health probe).

Run:  python -m windows_agent          (keeps running)
      python -m windows_agent --once   (probe once and exit; used for smoke tests)
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
import urllib.error
import urllib.request

import sentry_sdk

from windows_agent.config import ConfigError, get_settings
from windows_agent.logging_setup import configure_logging

logger = logging.getLogger("agent")
PROBE_INTERVAL_SECONDS = 30


def check_backend(api_url: str, timeout: float = 5.0) -> bool:
    url = f"{api_url}/health"
    try:
        # The URL scheme is restricted to http(s) by the settings validator.
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310
            return 200 <= response.status < 300
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def run(once: bool) -> int:
    settings = get_settings()
    configure_logging(settings.agent_log_level, settings.agent_environment)
    if settings.agent_sentry_dsn:
        sentry_sdk.init(
            dsn=settings.agent_sentry_dsn,
            environment=settings.agent_environment,
            send_default_pii=False,
        )
    logger.info("agent started", extra={"api_url": settings.agent_api_url})

    while True:
        reachable = check_backend(settings.agent_api_url)
        logger.log(
            logging.INFO if reachable else logging.WARNING,
            "backend health probe",
            extra={"reachable": reachable},
        )
        if once:
            return 0 if reachable else 1
        time.sleep(PROBE_INTERVAL_SECONDS)


def main() -> int:
    parser = argparse.ArgumentParser(description="Windows agent")
    parser.add_argument("--once", action="store_true", help="probe once, then exit")
    args = parser.parse_args()
    try:
        return run(args.once)
    except ConfigError as error:
        print(f"\n{error}\n", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
