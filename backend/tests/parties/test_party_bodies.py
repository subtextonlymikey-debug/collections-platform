"""Request bodies: create, patch, opt-in and merge parsing (pure)."""

from __future__ import annotations

import uuid

import pytest

from app.parties import schemas
from app.tenants.validation import ValidationFailure, gstin_check_character

GSTIN = "27AAAAA0000A1Z" + gstin_check_character("27AAAAA0000A1Z")


def refused(call, payload, field=None):
    with pytest.raises(ValidationFailure) as error:
        call(payload)
    if field is not None:
        assert error.value.field == field
    return error.value


def test_create_normalises_like_an_import():
    values = schemas.parse_create({
        "name": "  Sharma   Traders ", "phone": "98765 43210", "email": "Accounts@Sharma.EXAMPLE",
        "gstin": GSTIN.lower(), "credit_days": 45, "language": "hi", "notes": " call after 5 ",
        "tags": ["VIP ", "vip", "Wholesale"],
    })  # fmt: skip
    assert values == {
        "name": "Sharma Traders", "phone_e164": "+919876543210",
        "email": "accounts@sharma.example", "gstin": GSTIN, "credit_days": 45, "language": "hi",
        "notes": "call after 5", "tags": ["vip", "wholesale"],
    }  # fmt: skip


def test_create_needs_a_name_and_only_a_name():
    assert schemas.parse_create({"name": "A"}) == {"name": "A"}
    for payload in ({}, {"name": None}, {"phone": "9876543210"}):
        refused(schemas.parse_create, payload, "name")
    refused(schemas.parse_create, {"name": "   "}, "name")


@pytest.mark.parametrize(
    "extra",
    ["id", "tenant_id", "version", "deleted_at", "merged_into_id", "whatsapp_opt_in",
     "opt_in_source", "opt_in_at", "opt_in_phone", "data_source_id", "source_id", "source_hash",
     "name_lower", "missing_since", "created_at", "do_not_remind", "unknown"],
)
def test_create_rejects_every_field_a_client_must_not_set(extra):
    refused(schemas.parse_create, {"name": "A", extra: True}, extra)


@pytest.mark.parametrize(
    "extra",
    ["id", "tenant_id", "version", "deleted_at", "merged_into_id", "whatsapp_opt_in",
     "opt_in_source", "opt_in_at", "opt_in_phone", "data_source_id", "source_id", "source_hash",
     "phone_e164", "unknown"],
)
def test_patch_rejects_every_field_a_client_must_not_set(extra):
    refused(schemas.parse_patch, {extra: "x"}, extra)


def test_patch_only_returns_what_was_sent_and_allows_do_not_remind():
    assert schemas.parse_patch({}) == {}
    assert schemas.parse_patch({"do_not_remind": True, "notes": None, "phone": ""}) == {
        "do_not_remind": True, "notes": None, "phone_e164": None,
    }  # fmt: skip


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"name": None}, "name"), ({"name": ""}, "name"), ({"name": 5}, "name"),
        ({"name": "a\u0000b"}, "name"), ({"name": "x" * 201}, "name"),
        ({"name": "a\u202eb"}, "name"),
        ({"phone": "12345"}, "phone"), ({"phone": 9876543210}, "phone"),
        ({"email": "no-at"}, "email"), ({"email": ["a@b.co"]}, "email"),
        ({"gstin": "27AAAAA0000A1ZZ"}, "gstin"), ({"gstin": 5}, "gstin"),
        ({"credit_days": -1}, "credit_days"), ({"credit_days": 3651}, "credit_days"),
        ({"credit_days": "30"}, "credit_days"), ({"credit_days": True}, "credit_days"),
        ({"credit_days": 1.5}, "credit_days"), ({"credit_days": None}, "credit_days"),
        ({"language": "fr"}, "language"), ({"language": None}, "language"),
        ({"notes": 5}, "notes"), ({"notes": "x" * 2001}, "notes"),
        ({"notes": "a\u0000b"}, "notes"), ({"notes": "a\u202eb"}, "notes"),
        ({"tags": "vip"}, "tags"), ({"tags": None}, "tags"), ({"tags": [5]}, "tags"),
        ({"tags": ["x" * 41]}, "tags"), ({"tags": [""]}, "tags"),
        ({"tags": [f"t{i}" for i in range(51)]}, "tags"),
        ({"do_not_remind": "yes"}, "do_not_remind"), ({"do_not_remind": 1}, "do_not_remind"),
        ({"do_not_remind": None}, "do_not_remind"),
    ],
)
def test_bad_values_are_refused_by_field(payload, field):
    refused(schemas.parse_patch, payload, field)


def test_errors_never_contain_the_submitted_value():
    for payload in ({"phone": "SECRET-PHONE"}, {"email": "SECRET@x"}, {"gstin": "SECRETGSTIN12345"},
                    {"name": "SECRET\u0000NAME"}):  # fmt: skip
        assert "SECRET" not in str(refused(schemas.parse_patch, payload))


def test_not_an_object():
    for payload in (None, [], "x", 5):
        refused(schemas.parse_create, payload)
        refused(schemas.parse_patch, payload)


def test_notes_may_hold_new_lines_and_hindi():
    assert schemas.parse_patch({"notes": "a\r\nb\tc \u0915\u094d\u200d\u0937"})["notes"] == (
        "a\nb\tc \u0915\u094d\u200d\u0937"
    )


def test_source_owned_columns_are_exactly_the_canonical_fields():
    assert schemas.SOURCE_OWNED_COLUMNS == {"name", "phone_e164", "email", "gstin", "credit_days"}
    assert set(schemas.FIELDS) - {schemas.API_NAME[c] for c in schemas.SOURCE_OWNED_COLUMNS} == {
        "language", "notes", "tags", "do_not_remind",
    }  # fmt: skip


# ----- opt-in and merge bodies --------------------------------------------------------------


def test_opt_in_body_needs_exactly_source_and_at():
    assert schemas.parse_opt_in_body({"source": "signed_form", "at": "x"}) == ("signed_form", "x")
    for payload in ({}, {"source": "signed_form"}, {"at": "x"}, {"source": None, "at": "x"},
                    {"source": "s", "at": "x", "whatsapp_opt_in": True}, [], None):  # fmt: skip
        refused(schemas.parse_opt_in_body, payload)


def test_merge_body():
    a, b, c = (uuid.uuid4() for _ in range(3))
    assert schemas.parse_merge({"survivor_id": str(a), "merge_ids": [str(b), str(c)]}) == (
        a, (b, c),
    )
    bad = [
        {}, {"survivor_id": str(a)}, {"survivor_id": str(a), "merge_ids": []},
        {"survivor_id": str(a), "merge_ids": [str(a)]},  # itself
        {"survivor_id": str(a), "merge_ids": [str(b), str(b)]},
        {"survivor_id": "nope", "merge_ids": [str(b)]},
        {"survivor_id": str(a), "merge_ids": ["nope"]},
        {"survivor_id": str(a), "merge_ids": str(b)},
        {"survivor_id": str(a), "merge_ids": [str(uuid.uuid4()) for _ in range(51)]},
        {"survivor_id": str(a), "merge_ids": [str(b)], "tenant_id": str(c)},
        {"survivor_id": 5, "merge_ids": [str(b)]},
    ]
    for payload in bad:
        refused(schemas.parse_merge, payload)
