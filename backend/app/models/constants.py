"""Allowed values for status/type columns. Stored as text with CHECK constraints (never ENUM
types: they are painful to change and clash with the backward-compatible migration rule).
Migrations repeat these literals on purpose: a migration must never change when this file does.
"""

TENANT_STATUSES = ("active", "suspended")
USER_ROLES = ("owner", "accountant", "staff", "viewer")
DATA_SOURCE_KINDS = (
    "tally", "csv", "google_sheets", "zoho_books", "desktop_export",
    "email_pdf", "whatsapp_entry", "api", "manual",
)  # fmt: skip
DATA_SOURCE_STATUSES = ("active", "paused", "error", "disabled")
AGENT_STATUSES = ("online", "offline", "error", "updating")
LANGUAGES = ("en", "hi", "mr")
INVOICE_STATUSES = ("open", "partial", "paid", "disputed", "written_off", "cancelled")
PAYMENT_METHODS = ("upi", "bank", "cash", "cheque", "other")
PAYMENT_SOURCES = ("razorpay", "manual", "import", "tally_sync")
SYNC_STATUSES = ("running", "succeeded", "failed", "partial")
WEBHOOK_SOURCES = ("whatsapp", "razorpay", "other")

# E.164: '+', country code not starting with 0, 8 to 15 digits in total.
E164_REGEX = r"^\+[1-9][0-9]{7,14}$"
CURRENCY_REGEX = r"^[A-Z]{3}$"
# Top-level keys that must never appear in data_sources.config (secrets do not belong there).
SECRET_CONFIG_KEYS = (
    "password", "secret", "token", "api_key", "apikey",
    "access_token", "refresh_token", "client_secret", "private_key",
)  # fmt: skip
