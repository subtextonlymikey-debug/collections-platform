"""Column types."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import Numeric
from sqlalchemy.types import TypeDecorator

_CENT = Decimal("0.01")


class Money(TypeDecorator):
    """NUMERIC(14,2) that only accepts exact values.

    Rejects float (0.1 + 0.2 != 0.3) and anything with more than 2 decimal places, instead of
    letting PostgreSQL round it silently. Reads come back as Decimal.
    """

    impl = Numeric(14, 2, asdecimal=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, bool) or isinstance(value, float):
            raise TypeError("Money must be a Decimal (or int / str), never float or bool")
        if isinstance(value, (int, str)):
            value = Decimal(value)
        if not isinstance(value, Decimal):
            raise TypeError(f"Money cannot be built from {type(value).__name__}")
        if not value.is_finite():
            raise ValueError("Money must be a finite number")
        if value != value.quantize(_CENT):
            raise ValueError(f"Money has more than 2 decimal places: {value}")
        return value
