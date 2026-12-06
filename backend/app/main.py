from __future__ import annotations

import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import debug, health
from app.config import ConfigError, Settings, get_settings
from app.logging_config import configure_logging
from app.middleware import RequestContextMiddleware
from app.sentry_setup import init_sentry

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(
        settings.log_level, settings.service_name, settings.environment, settings.release_version
    )
    init_sentry(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        logger.info("backend started", extra={"app_domain": settings.app_domain})
        yield
        logger.info("backend stopping")

    app = FastAPI(
        title="Platform API",
        version=settings.release_version,
        lifespan=lifespan,
        # No interactive docs on the public production host.
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
    )
    app.state.settings = settings
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health.router)
    if not settings.is_production:
        app.include_router(debug.router)
    return app


def _build() -> FastAPI:
    try:
        return create_app()
    except ConfigError as error:
        # Fail loudly and early: print the full reason, then exit non-zero.
        print(f"\n{error}\n", file=sys.stderr, flush=True)
        raise SystemExit(1) from None


app = _build()
