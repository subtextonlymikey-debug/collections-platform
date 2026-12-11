"""Every platform limit in one place, so the product owner can change a value in one line.

If you change a value that is also enforced by a database CHECK (contact window, logo size,
credit days, ...), add a NEW migration that changes the CHECK: migrations are frozen history.
"""

from datetime import time, timedelta

# --- Contact window: protects a tenant's customers from late-night contact (OWNER decision) ---
CONTACT_WINDOW_EARLIEST = time(8, 0)   # a window may not start before this (local time)
CONTACT_WINDOW_LATEST = time(21, 0)    # ... or end after this
CONTACT_WINDOW_MIN_LENGTH = timedelta(hours=1)
DEFAULT_CONTACT_WINDOW_START = time(9, 0)
DEFAULT_CONTACT_WINDOW_END = time(19, 0)
DEFAULT_CONTACT_DAYS = (1, 2, 3, 4, 5, 6)  # ISO weekdays: Monday=1 ... Sunday=7 (Mon to Sat)

# --- Settings defaults ---
DEFAULT_TIMEZONE = "Asia/Kolkata"
DEFAULT_LANGUAGE = "en"
LANGUAGES = ("en", "hi", "mr")
DEFAULT_CREDIT_DAYS = 30
MAX_CREDIT_DAYS = 365
DEFAULT_FINANCIAL_YEAR_START_MONTH = 4

# --- Text and files ---
MAX_NAME_LENGTH = 200
MAX_ADDRESS_LINE_LENGTH = 200
MAX_CITY_LENGTH = 100
MAX_EMAIL_LENGTH = 254
MAX_HOLIDAYS_PER_TENANT = 200
MAX_HOLIDAY_NAME_LENGTH = 100
MAX_LOGO_BYTES = 256 * 1024

# --- Operator tool ---
SLUG_MIN_LENGTH = 3
SLUG_MAX_LENGTH = 40
RESERVED_SLUGS = frozenset({
    "admin", "api", "www", "app", "root", "support", "static", "mail", "login", "help", "status",
})  # fmt: skip
