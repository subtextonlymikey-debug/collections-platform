"""Company profile, tenant settings and holidays (P4). One profile row and one settings row per
tenant (unique tenant_id), many holidays. All three follow the "Adding a table" checklist in
docs/database.md: tenant_id, composite foreign keys, row level security (migration 0011).

The validation rules live in app/tenants/validation.py; the CHECK constraints below repeat what a
database can enforce, as a second line of defence (a time zone name and the GSTIN check
character cannot be checked in SQL, only in code).
"""

from __future__ import annotations

import uuid
from datetime import date, time

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKeyConstraint,
    Integer,
    LargeBinary,
    SmallInteger,
    Text,
    Time,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantMixin, TimestampMixin, UUIDPrimaryKeyMixin


class TenantProfile(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    """The company's details. ``version`` is bumped by a database trigger on every UPDATE and is
    the ETag for safe concurrent edits (the API updates ``WHERE version = :if_match``)."""

    __tablename__ = "tenant_profile"

    legal_name: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    gstin: Mapped[str | None] = mapped_column(Text)
    pan: Mapped[str | None] = mapped_column(Text)
    address_line1: Mapped[str | None] = mapped_column(Text)
    address_line2: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(Text)
    state_code: Mapped[str | None] = mapped_column(Text)
    pincode: Mapped[str | None] = mapped_column(Text)
    contact_phone: Mapped[str | None] = mapped_column(Text)
    contact_email: Mapped[str | None] = mapped_column(Text)
    brand_color: Mapped[str | None] = mapped_column(Text)
    # Large: not loaded unless asked for.
    logo: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    logo_content_type: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(Uuid)

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "updated_by"], ["users.tenant_id", "users.id"]),
        UniqueConstraint("tenant_id"),
        CheckConstraint(
            (
                r"char_length(legal_name) BETWEEN 1 AND 200 AND legal_name = "
                r"btrim(legal_name) AND legal_name !~ '[[:cntrl:]]'"
            ),
            name="legal_name_valid",
        ),
        CheckConstraint(
            (
                r"char_length(display_name) BETWEEN 1 AND 200 AND display_name = "
                r"btrim(display_name) AND display_name !~ '[[:cntrl:]]'"
            ),
            name="display_name_valid",
        ),
        CheckConstraint(
            (
                r"address_line1 IS NULL OR (char_length(address_line1) BETWEEN 1 AND 200"
                r" AND address_line1 = btrim(address_line1) AND address_line1 !~ "
                r"'[[:cntrl:]]')"
            ),
            name="address_line1_valid",
        ),
        CheckConstraint(
            (
                r"address_line2 IS NULL OR (char_length(address_line2) BETWEEN 1 AND 200"
                r" AND address_line2 = btrim(address_line2) AND address_line2 !~ "
                r"'[[:cntrl:]]')"
            ),
            name="address_line2_valid",
        ),
        CheckConstraint(
            (
                r"city IS NULL OR (char_length(city) BETWEEN 1 AND 100 AND city = "
                r"btrim(city) AND city !~ '[[:cntrl:]]')"
            ),
            name="city_valid",
        ),
        CheckConstraint(
            (
                r"gstin IS NULL OR gstin ~ "
                r"'^(0[1-9]|[12][0-9]|3[0-8]|97|99)[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$'"
            ),
            name="gstin_format",
        ),
        CheckConstraint(
            r"pan IS NULL OR pan ~ '^[A-Z]{5}[0-9]{4}[A-Z]$'",
            name="pan_format",
        ),
        CheckConstraint(
            r"state_code IS NULL OR state_code ~ '^(0[1-9]|[12][0-9]|3[0-8])$'",
            name="state_code_valid",
        ),
        CheckConstraint(
            r"pincode IS NULL OR pincode ~ '^[1-9][0-9]{5}$'",
            name="pincode_format",
        ),
        CheckConstraint(
            r"contact_phone IS NULL OR contact_phone ~ '^\+91[6-9][0-9]{9}$'",
            name="contact_phone_format",
        ),
        CheckConstraint(
            (
                r"contact_email IS NULL OR (char_length(contact_email) <= 254 AND "
                r"contact_email = lower(contact_email) AND contact_email ~ "
                r"'^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$')"
            ),
            name="contact_email_valid",
        ),
        CheckConstraint(
            r"brand_color IS NULL OR brand_color ~ '^#[0-9A-F]{6}$'",
            name="brand_color_format",
        ),
        CheckConstraint(
            r"logo IS NULL OR octet_length(logo) BETWEEN 1 AND 262144",
            name="logo_size",
        ),
        CheckConstraint(
            (
                r"(logo IS NULL AND logo_content_type IS NULL) OR (logo IS NOT NULL AND "
                r"logo_content_type IS NOT NULL AND ((logo_content_type = 'image/png' "
                r"AND substring(logo FROM 1 FOR 8) = '\x89504e470d0a1a0a'::bytea AND "
                r"substring(logo FROM 13 FOR 4) = '\x49484452'::bytea) OR "
                r"(logo_content_type = 'image/jpeg' AND substring(logo FROM 1 FOR 3) = "
                r"'\xffd8ff'::bytea)))"
            ),
            name="logo_matches_type",
        ),
        CheckConstraint(
            r"version >= 1",
            name="version_positive",
        ),
    )


class TenantSettings(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "tenant_settings"

    timezone: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'Asia/Kolkata'")
    )
    default_language: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'en'")
    )
    default_credit_days: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("30")
    )
    financial_year_start_month: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("4")
    )
    contact_window_start: Mapped[time] = mapped_column(
        Time, nullable=False, server_default=text("'09:00'")
    )
    contact_window_end: Mapped[time] = mapped_column(
        Time, nullable=False, server_default=text("'19:00'")
    )
    # Weekdays as a 7-bit number, Monday = bit 0 (63 = Monday to Saturday). The CHECK below makes
    # an empty set impossible, so "contact is never allowed" cannot be stored.
    contact_days_mask: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("63")
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(Uuid)

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "updated_by"], ["users.tenant_id", "users.id"]),
        UniqueConstraint("tenant_id"),
        CheckConstraint(
            (
                r"char_length(timezone) BETWEEN 1 AND 64 AND timezone ~ "
                r"'^[A-Za-z0-9_+/-]+$'"
            ),
            name="timezone_format",
        ),
        CheckConstraint(
            r"default_language IN ('en', 'hi', 'mr')",
            name="language_valid",
        ),
        CheckConstraint(
            r"default_credit_days BETWEEN 0 AND 365",
            name="credit_days_range",
        ),
        CheckConstraint(
            r"financial_year_start_month BETWEEN 1 AND 12",
            name="fy_start_month_range",
        ),
        CheckConstraint(
            r"contact_days_mask BETWEEN 1 AND 127",
            name="contact_days_not_empty",
        ),
        CheckConstraint(
            r"contact_window_start >= TIME '08:00'",
            name="window_not_before_0800",
        ),
        CheckConstraint(
            r"contact_window_end <= TIME '21:00'",
            name="window_not_after_2100",
        ),
        CheckConstraint(
            r"contact_window_end - contact_window_start >= INTERVAL '1 hour'",
            name="window_min_one_hour",
        ),
        CheckConstraint(
            r"version >= 1",
            name="version_positive",
        ),
    )


class TenantHoliday(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    """Days on which customers are not contacted. At most 200 per tenant (database trigger)."""

    __tablename__ = "tenant_holidays"

    holiday_date: Mapped[date] = mapped_column(Date, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "holiday_date"),
        CheckConstraint(
            (
                r"char_length(name) BETWEEN 1 AND 100 AND name = btrim(name) AND name !~"
                r" '[[:cntrl:]]'"
            ),
            name="name_valid",
        ),
    )
