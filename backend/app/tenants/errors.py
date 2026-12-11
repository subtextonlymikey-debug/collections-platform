"""HTTP errors of the P4 routes, in the same shape as ``app.auth.errors``.

``register_tenant_error_handlers`` turns the plain exceptions of ``app.tenants`` (which know
nothing about HTTP) into the standard ``{"error": {"code", "message"}}`` answer:

* ``ValidationFailure``  -> 422 (field name and rule only, never the submitted value)
* ``ResourceNotFound``   -> 404 (a row of another tenant is simply not visible: 404, never 403)
* ``StaleVersion``       -> 412, with the current ETag so the client can re-read and retry
* ``HolidayExists``      -> 409
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.auth.errors import ApiError, error_response
from app.tenants.payloads import format_etag
from app.tenants.service import HolidayExists, ResourceNotFound, StaleVersion
from app.tenants.validation import ValidationFailure


class PreconditionRequired(ApiError):
    status_code = 428
    code = "precondition_required"
    message = "Send the ETag you received from the GET in an If-Match header"


class PayloadTooLarge(ApiError):
    status_code = 413
    code = "payload_too_large"
    message = "The request body is too large"


def register_tenant_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ValidationFailure)
    async def _validation(_: Request, error: ValidationFailure) -> JSONResponse:
        return error_response(422, "validation_error", f"{error.field}: {error.message}")

    @app.exception_handler(ResourceNotFound)
    async def _not_found(_: Request, __: ResourceNotFound) -> JSONResponse:
        return error_response(404, "not_found", "Not found")

    @app.exception_handler(StaleVersion)
    async def _stale(_: Request, error: StaleVersion) -> JSONResponse:
        return error_response(
            412,
            "precondition_failed",
            "The resource changed since you read it. Fetch it again and retry",
            {"ETag": format_etag(error.current_version)},
        )

    @app.exception_handler(HolidayExists)
    async def _holiday_exists(_: Request, error: HolidayExists) -> JSONResponse:
        return error_response(409, "holiday_exists", str(error))
