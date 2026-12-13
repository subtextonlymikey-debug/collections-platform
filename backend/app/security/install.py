"""Plugs the security layer into the FastAPI app (called once from create_app).

Middleware order, outermost first:  RequestContext (P1: request id, access log)
  -> SecurityHeaders -> CORS -> RequestLimits -> the application.
Security headers wrap everything, including the error responses of the limits middleware and
the CORS pre-flight answers.
"""

from __future__ import annotations

import logging
import time

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.middleware.cors import CORSMiddleware

from app.config import Settings
from app.security.errors import SecurityError, error_body
from app.security.headers import SecurityHeadersMiddleware
from app.security.ratelimit import PostgresCounterStore, RateLimiter, build_counter_engine
from app.security.request_limits import RequestLimits, RequestLimitsMiddleware, UploadRule

logger = logging.getLogger(__name__)

# The logo route (P4) takes a PNG or JPEG body instead of JSON, with its own size limit.
LOGO_PATH = "/company/logo"
LOGO_TYPES = frozenset({"image/png", "image/jpeg"})


def request_limits_from(settings: Settings) -> RequestLimits:
    return RequestLimits(
        max_body_bytes=settings.max_request_body_bytes,
        max_json_depth=settings.max_json_depth,
        max_json_list_length=settings.max_json_list_length,
        uploads=(UploadRule("PUT", LOGO_PATH, LOGO_TYPES, settings.max_logo_request_bytes),),
    )


def _security_error_handler(_: Request, error: Exception) -> JSONResponse:
    if not isinstance(error, SecurityError):
        raise error
    return JSONResponse(
        error_body(error.code, error.message),
        status_code=error.status,
        headers=error.headers,
    )


def _validation_error_handler(_: Request, error: Exception) -> JSONResponse:
    """422 with fixed text, exactly like P3: nothing the client sent (field names included) is
    echoed back, because details can carry submitted secrets."""
    if not isinstance(error, RequestValidationError):
        raise error
    body = error_body("validation_error", "Invalid request body or parameters")
    return JSONResponse(body, status_code=422)


def install_security(app: FastAPI, settings: Settings) -> None:
    app.add_exception_handler(SecurityError, _security_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)

    app.add_middleware(RequestLimitsMiddleware, limits=request_limits_from(settings))
    origins = settings.cors_origins
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=False,  # bearer tokens, not cookies: credentials are never needed
            allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "If-Match", "X-Request-ID"],
            expose_headers=["ETag", "Retry-After", "X-Request-ID"],
            max_age=600,
        )
    app.add_middleware(SecurityHeadersMiddleware)

    engine = build_counter_engine(settings.app_database_url, settings.service_name)
    app.state.rate_limiter = RateLimiter(
        PostgresCounterStore(engine), settings.secret_key.get_secret_value(), time.time
    )
    app.state.counter_engine = engine
