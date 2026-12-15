"""List parameters, cursors and the prefix bound: pure."""

from __future__ import annotations

import uuid

import pytest

from app.parties import query
from app.parties.query import PartyQueryError, parse_party_query, prefix_upper_bound
from app.tenants.validation import gstin_check_character

GSTIN = "27AAAAA0000A1Z" + gstin_check_character("27AAAAA0000A1Z")


def parse(**params):
    return parse_party_query(list(params.items()))


def test_defaults():
    q = parse()
    assert (q.prefix, q.limit, q.include_deleted, q.cursor, q.can_message) == (
        None, 50, False, None, None,
    )


def test_every_filter():
    cursor = query.encode_cursor(uuid.UUID(int=7))
    q = parse(q="  Shar  MA ", phone="98765 43210", gstin=GSTIN, language="mr",
              can_message="true", do_not_remind="false", tag=" VIP ", include_deleted="true",
              cursor=cursor, limit="100")  # fmt: skip
    assert q.prefix == "shar ma" and q.phone == "+919876543210" and q.gstin == GSTIN
    assert (q.language, q.can_message, q.do_not_remind, q.tag) == ("mr", True, False, "vip")
    assert (q.include_deleted, q.cursor, q.limit) == (True, uuid.UUID(int=7), 100)


@pytest.mark.parametrize(
    ("pairs", "field"),
    [
        ([("nope", "1")], "nope"),
        ([("limit", "5"), ("limit", "6")], "limit"),
        ([("q", "a"), ("q", "b")], "q"),
        ([("limit", "0")], "limit"), ([("limit", "101")], "limit"), ([("limit", "-1")], "limit"),
        ([("limit", "abc")], "limit"), ([("limit", "1e2")], "limit"), ([("limit", "")], "limit"),
        ([("cursor", "!!!")], "cursor"), ([("cursor", "AAAA")], "cursor"),
        ([("cursor", "x" * 101)], "cursor"),
        ([("q", "")], "q"), ([("q", "a\u0000b")], "q"), ([("q", "x" * 101)], "q"),
        ([("phone", "123")], "phone"), ([("gstin", "27AAAAA0000A1ZZ")], "gstin"),
        ([("language", "fr")], "language"), ([("language", "EN")], "language"),
        ([("can_message", "yes")], "can_message"), ([("can_message", "True")], "can_message"),
        ([("do_not_remind", "1")], "do_not_remind"),
        ([("include_deleted", "TRUE")], "include_deleted"),
        ([("tag", "a\u0000")], "tag"),
    ],
)
def test_bad_parameters_are_refused(pairs, field):
    with pytest.raises(PartyQueryError) as error:
        parse_party_query(pairs)
    assert error.value.field == field


def test_a_cursor_that_is_not_ours_is_refused():
    import base64

    for raw in (b"p2:" + str(uuid.uuid4()).encode(), b"p1:not-a-uuid", b"[1,2]", b"\xff\xfe"):
        token = base64.urlsafe_b64encode(raw).decode().rstrip("=")
        with pytest.raises(PartyQueryError):
            parse(cursor=token)


def test_cursor_round_trip_and_no_personal_data():
    ident = uuid.uuid4()
    token = query.encode_cursor(ident)
    assert query.decode_cursor(token) == ident
    assert len(token) <= 100 and "=" not in token


def test_error_text_never_echoes_the_value():
    for pairs in ([("phone", "SECRETNUMBER")], [("q", "SECRET\u0000")], [("cursor", "SECRET!")]):
        with pytest.raises(PartyQueryError) as error:
            parse_party_query(pairs)
        assert "SECRET" not in str(error.value)


@pytest.mark.parametrize(
    ("prefix", "bound"),
    [
        ("abc", "abd"), ("a", "b"), ("shar ma", "shar mb"), ("z", "{"),
        ("\u0915\u093e", "\u0915\u093f"),
        ("a\U0010ffff", "b"),  # the last character cannot be incremented: carry
        ("a\ud7fe", "a\ud7ff"),
        ("\U0010ffff", None),
    ],
)
def test_prefix_upper_bound(prefix, bound):
    assert prefix_upper_bound(prefix) == bound


def test_the_bound_really_brackets_every_string_with_the_prefix():
    for prefix in ("abc", "p", "sh\u00e9", "\u0915"):
        bound = prefix_upper_bound(prefix)
        for tail in ("", "a", "zzz", "\u0900", "\U0010ffff" * 2):
            assert prefix <= prefix + tail < bound
    assert prefix_upper_bound("abc") == "abd"
    assert not "abd" < "abd" and "abd" >= prefix_upper_bound("abc")


def test_the_surrogate_gap_is_skipped():
    assert prefix_upper_bound("a\ud7ff") == "a\ue000"


def test_duplicate_query():
    assert query.parse_duplicate_query([]) == (None, 50)
    assert query.parse_duplicate_query([("reason", "phone"), ("limit", "5")]) == ("phone", 5)
    for pairs in ([("reason", "email")], [("q", "x")], [("limit", "101")]):
        with pytest.raises(PartyQueryError):
            query.parse_duplicate_query(pairs)
