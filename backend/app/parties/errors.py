"""Errors of the party endpoints, in the standard ``{"error": {"code", "message"}}`` shape.

They are ``ApiError`` subclasses, so the handler P3 already registered answers them. Messages are
fixed text: never a submitted value, SQL or an internal id. Not found (404), a stale ETag (412),
a missing If-Match (428) and a refused field (422) reuse the P4 errors.
"""

from __future__ import annotations

from app.auth.errors import ApiError


class ManagedBySource(ApiError):
    status_code = 409
    code = "managed_by_source"
    message = "This field comes from the connected source. Change it in the source system"


class HasOpenInvoices(ApiError):
    status_code = 409
    code = "has_open_invoices"
    message = "This customer still has open, partly paid or disputed invoices"


class PartyDeleted(ApiError):
    status_code = 409
    code = "party_deleted"
    message = "This customer is deleted. Restore it first"


class NotDeleted(ApiError):
    status_code = 409
    code = "not_deleted"
    message = "This customer is not deleted"


class MergedParty(ApiError):
    status_code = 409
    code = "merged_party"
    message = "A customer that was merged into another one cannot be restored"


class PhoneRequired(ApiError):
    status_code = 409
    code = "phone_required"
    message = "Add a phone number before recording consent"


class DatabaseRejected(ApiError):
    status_code = 422
    code = "database_rejected"
    message = "The change was refused by the database rules"


class Busy(ApiError):
    status_code = 503
    code = "busy"
    message = "The system is busy. Try again in a moment"
    headers = {"Retry-After": "2"}  # noqa: RUF012  (read only, like the P3 headers)


class StorageError(ApiError):
    status_code = 500
    code = "storage_error"
    message = "The change could not be saved"
