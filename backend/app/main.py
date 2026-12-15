from __future__ import annotations

import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.engine import Engine

from app.api import agent, api_keys, auth, debug, health, parties, tenants, users
from app.auth.dependencies import require
from app.auth.errors import register_error_handlers
from app.auth.factory import build_auth_service
from app.auth.middleware import NoStoreMiddleware
from app.config import ConfigError, Settings, get_settings, warn_missing_integrations
from app.db import get_engine
from app.logging_config import configure_logging
from app.middleware import RequestContextMiddleware
from app.security.audit_routes import create_audit_router
from app.security.install import install_security
from app.security.isolation import check_isolation, enforce_isolation
from app.sentry_setup import init_sentry
from app.tenants.errors import register_tenant_error_handlers

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(
        settings.log_level, settings.service_name, settings.environment, settings.release_version
    )
    init_sentry(settings)
    warn_missing_integrations(settings)

    @asynccontextmanager
    async def lifespan(started: FastAPI) -> AsyncIterator[None]:
        # Refuses to start (staging, production) if tenants are not isolated; warns in local.
        started.state.isolation_report = enforce_isolation(
            is_local=settings.is_local, checker=lambda: check_isolation(engine or get_engine())
        )
        logger.info("backend started", extra={"app_domain": settings.app_domain})
        yield
        logger.info("backend stopping")

    app = FastAPI(
        title="Platform API",
        version=settings.release_version,
        lifespan=lifespan,
        # Interactive docs and the schema exist ONLY when ENVIRONMENT=local. Staging is
        # reachable from the internet, so it hides them exactly like production.
        docs_url="/docs" if settings.is_local else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.is_local else None,
    )
    app.state.settings = settings
    app.state.auth = build_auth_service(settings, engine)
    register_error_handlers(app)
    register_tenant_error_handlers(app)
    install_security(app, settings)  # after the P3 handlers: one error shape; innermost middleware
    app.add_middleware(NoStoreMiddleware)
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health.router)
    for router in (
        auth.router, users.router, api_keys.router, agent.router, tenants.router, parties.router
    ):
        app.include_router(router)
    app.include_router(
        create_audit_router(
            require("audit:read"), engine_for=lambda request: request.app.state.auth.engine
        )
    )
    if settings.is_local:
        app.include_router(debug.router)
    return app


def _build() -> FastAPI:
    try:
        return create_app()
    except ConfigError as error:
        # Fail loudly and early: print the full reason, then exit non-zero.
        print(f"\n{error}\n", file=sys.stderr, flush=True)
        raise SystemExit(1) from None


_app: FastAPI | None = None


def __getattr__(name: str) -> FastAPI:
    # `app.main:app` (uvicorn) is built on first use, so merely importing this module
    # never reads settings. A bad configuration still stops the server at startup.
    global _app
    if name != "app":
        raise AttributeError(name)
    if _app is None:
        _app = _build()
    return _app
