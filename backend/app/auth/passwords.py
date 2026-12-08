"""Argon2id password hashing and the password policy."""

from __future__ import annotations

import unicodedata
from functools import lru_cache
from pathlib import Path

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MAX_LENGTH = 128
_COMMON_FILE = Path(__file__).with_name("common_passwords.txt")


class PasswordPolicyError(ValueError):
    """The password is not acceptable. The message never contains the password."""


@lru_cache
def _common_passwords() -> frozenset[str]:
    lines = _COMMON_FILE.read_text(encoding="utf-8").splitlines()
    return frozenset(line.strip().casefold() for line in lines if line.strip())


def normalize(password: str) -> str:
    """Unicode NFKC, so visually identical passwords hash identically on every device."""
    return unicodedata.normalize("NFKC", password)


def validate_password(password: str, *, email: str | None = None, min_length: int = 12) -> None:
    if "\x00" in password:
        raise PasswordPolicyError("Password must not contain null bytes")
    value = normalize(password)
    if len(value) < min_length or len(value) > MAX_LENGTH:
        raise PasswordPolicyError(f"Password must be {min_length} to {MAX_LENGTH} characters long")
    if email and value.casefold() == normalize(email).casefold():
        raise PasswordPolicyError("Password must not be your e-mail address")
    if value.casefold() in _common_passwords():
        raise PasswordPolicyError("Password is too common")


class PasswordService:
    def __init__(self, time_cost: int, memory_kib: int, parallelism: int) -> None:
        self._hasher = PasswordHasher(
            time_cost=time_cost, memory_cost=memory_kib, parallelism=parallelism, type=Type.ID
        )
        self._dummy_hash: str | None = None

    def hash(self, password: str) -> str:
        return self._hasher.hash(normalize(password))

    def verify(self, stored_hash: str, password: str) -> bool:
        try:
            return self._hasher.verify(stored_hash, normalize(password))
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    def needs_rehash(self, stored_hash: str) -> bool:
        try:
            return self._hasher.check_needs_rehash(stored_hash)
        except InvalidHashError:
            return True

    def dummy_verify(self, password: str) -> None:
        """Spend the same time as a real check, so unknown e-mails cannot be told apart."""
        if self._dummy_hash is None:
            self._dummy_hash = self._hasher.hash("not-a-real-account-password")
        self.verify(self._dummy_hash, password)


@lru_cache
def get_password_service(time_cost: int, memory_kib: int, parallelism: int) -> PasswordService:
    return PasswordService(time_cost, memory_kib, parallelism)
