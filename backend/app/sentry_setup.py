"""Sentry initialisation (no-op when no DSN is configured, which is allowed only locally)."""

from __future__ import annotations

import logging

import sentry_sdk

from app.config import Settings
from app.security.redaction import scrub_sentry_breadcrumb, scrub_sentry_event

logger = logging.getLogger(__name__)


def init_sentry(settings: Settings) -> bool:
    if not settings.sentry_dsn:
        logger.warning("Sentry disabled: SENTRY_DSN is not set")
        return False
    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.environment,
        release=settings.release_version,
        traces_sample_rate=settings.sentry_traces_sample_rate,
        send_default_pii=False,
        before_send=scrub_sentry_event,  # no credentials, cookies, bodies or query strings
        before_breadcrumb=scrub_sentry_breadcrumb,
        server_name=settings.service_name,
    )
    logger.info("Sentry enabled")
    return True
