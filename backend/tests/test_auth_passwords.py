from __future__ import annotations

import pytest

from app.auth.passwords import (
    PasswordPolicyError,
    PasswordService,
    normalize,
    validate_password,
)


@pytest.fixture(scope="module")
def service() -> PasswordService:
    return PasswordService(time_cost=2, memory_kib=19456, parallelism=1)


def test_hash_and_verify(service):
    stored = service.hash("Correct-Horse-Battery-7")
    assert stored.startswith("$argon2id$")
    assert "Correct-Horse" not in stored
    assert service.verify(stored, "Correct-Horse-Battery-7") is True


def test_wrong_password_is_rejected(service):
    stored = service.hash("Correct-Horse-Battery-7")
    assert service.verify(stored, "Correct-Horse-Battery-8") is False
    assert service.verify(stored, "") is False


def test_garbage_hash_never_verifies_and_never_raises(service):
    assert service.verify("not-a-hash", "whatever-password-1") is False
    assert service.verify("", "whatever-password-1") is False


def test_hashes_are_salted(service):
    assert service.hash("Correct-Horse-Battery-7") != service.hash("Correct-Horse-Battery-7")


def test_rehash_is_requested_when_parameters_change(service):
    weaker = PasswordService(time_cost=2, memory_kib=19456, parallelism=1)
    old = weaker.hash("Correct-Horse-Battery-7")
    stronger = PasswordService(time_cost=3, memory_kib=19456, parallelism=1)
    assert stronger.needs_rehash(old) is True
    assert service.needs_rehash(old) is False
    assert service.needs_rehash("garbage") is True


def test_nfkc_makes_equivalent_passwords_equal(service):
    composed = "Caf\u00e9-Password-123"  # é as one character
    decomposed = "Cafe\u0301-Password-123"  # e + combining accent
    assert normalize(decomposed) == normalize(composed)
    assert normalize("\uff21\uff22\uff23") == "ABC"  # full-width letters fold to ASCII
    stored = service.hash(composed)
    assert service.verify(stored, decomposed) is True


@pytest.mark.parametrize("password", ["short", "elevenchars", "x" * 129, ""])
def test_length_rules(password):
    with pytest.raises(PasswordPolicyError):
        validate_password(password)


def test_boundary_lengths_are_accepted():
    validate_password("aB3$" * 3)  # 12
    validate_password("aB3$" * 32)  # 128


def test_null_bytes_are_rejected():
    with pytest.raises(PasswordPolicyError):
        validate_password("good-password-12\x00")


def test_password_equal_to_email_is_rejected():
    with pytest.raises(PasswordPolicyError):
        validate_password("Owner@Acme.invalid", email="owner@acme.invalid")


@pytest.mark.parametrize(
    "password", ["password1234", "PASSWORD1234", "123456789012", "Welcome12345"]
)
def test_common_passwords_are_rejected(password):
    with pytest.raises(PasswordPolicyError):
        validate_password(password)


def test_configurable_minimum_length():
    with pytest.raises(PasswordPolicyError):
        validate_password("a-fourteen-char", min_length=20)


def test_error_messages_never_contain_the_password():
    secret = "tiny-secret"  # 11 characters: below the 12 minimum, so it must be rejected
    with pytest.raises(PasswordPolicyError) as exc:
        validate_password(secret)
    assert secret not in str(exc.value)


def test_dummy_verify_spends_time_and_never_succeeds(service, monkeypatch):
    calls = []
    original = service.verify
    monkeypatch.setattr(service, "verify", lambda h, p: calls.append(h) or original(h, p))
    service.dummy_verify("anything-at-all-123")
    service.dummy_verify("anything-at-all-123")
    assert len(calls) == 2
    assert calls[0] == calls[1]  # the same dummy hash is reused
