"""The one base model for request bodies: unknown fields are rejected and strings are trimmed."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ExactModel(BaseModel):
    """For P3's request bodies: unknown fields are rejected, but strings are NOT trimmed
    (a password is taken exactly as typed)."""

    model_config = ConfigDict(extra="forbid")
