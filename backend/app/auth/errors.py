"""One error shape for the whole API: {"error": {"code": "...", "message": "..."}}.

Messages are fixed text: never SQL, stack traces, internal ids, secrets or hashes.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

BEARER = {"WWW-Authenticate": "Bearer"}


class ApiError(Exception):
    status_code = 400
    code = "bad_request"
    message = "Bad request"
    headers: dict[str, str] | None = None

    def __init__(self, message: str | None = None, *, code: str | None = None) -> None:
        super().__init__(message or self.message)
        self.message = message or self.message
        self.code = code or self.code


class NotAuthenticated(ApiError):
    status_code = 401
    code = "not_authenticated"
    message = "Authentication required"
    headers = BEARER


class InvalidToken(ApiError):
    status_code = 401
    code = "invalid_token"
    message = "Invalid or expired token"
    headers = BEARER


class InvalidCredentials(ApiError):
    status_code = 401
    code = "invalid_credentials"
    message = "Invalid workspace, email or password"
    headers = BEARER


class InvalidRefreshToken(ApiError):
    status_code = 401
    code = "invalid_refresh_token"
    message = "Invalid or expired refresh token"
    headers = BEARER


class Forbidden(ApiError):
    status_code = 403
    code = "forbidden"
    message = "You do not have permission to do this"


class PasswordChangeRequired(ApiError):
    status_code = 403
    code = "password_change_required"
    message = "You must change your temporary password first"


class NotFound(ApiError):
    status_code = 404
    code = "not_found"
    message = "Not found"


class Conflict(ApiError):
    status_code = 409
    code = "conflict"
    message = "The request conflicts with the current state"


class WeakPassword(ApiError):
    status_code = 422
    code = "weak_password"
    message = "Password does not meet the requirements"


def error_response(
    status_code: int, code: str, message: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message}}, status_code=status_code, headers=headers
    )


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, error: ApiError) -> JSONResponse:
        return error_response(error.status_code, error.code, error.message, error.headers)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, error: StarletteHTTPException) -> JSONResponse:
        codes = {404: "not_found", 405: "method_not_allowed", 401: "not_authenticated"}
        messages = {404: "Not found", 405: "Method not allowed", 401: "Authentication required"}
        status = error.status_code
        headers = BEARER if status == 401 else None
        return error_response(
            status, codes.get(status, "http_error"), messages.get(status, "Request failed"), headers
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, __: RequestValidationError) -> JSONResponse:
        # Field details are omitted on purpose: they can echo submitted secrets back.
        return error_response(422, "validation_error", "Invalid request body or parameters")
