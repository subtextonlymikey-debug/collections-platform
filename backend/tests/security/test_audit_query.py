"""GET /audit parameters and cursors, and the audit context (pure, no database)."""

from __future__ import annotations

import base64
import json
import uuid
from datetime import UTC, datetime

import pytest

from app.security.audit_query import (
    MAX_LIMIT,
    AuditQueryError,
    decode_cursor,
    encode_cursor,
    parse_audit_query,
)
from app.security.context import MAX_USER_AGENT, build_audit_context, clean_user_agent

USER = uuid.UUID("11111111-2222-3333-4444-555555555555")


def parse(**params):
    return parse_audit_query(list(params.items()))


def rejects(field, pairs):
    with pytest.raises(AuditQueryError) as error:
        parse_audit_query(pairs)
    assert error.value.field == field
    return error.value


# --- happy path ---


def test_no_parameters_gives_the_defaults():
    query = parse()
    assert (query.action, query.entity, query.user_id, query.since, query.until) == (None,) * 5
    assert query.cursor is None
    assert query.limit == 50


def test_all_filters_are_parsed():
    query = parse(
        action="company.update", entity="tenant_profile", user=str(USER),
        since="2026-12-01T00:00:00Z", until="2026-12-07T23:59:59+05:30", limit="25",
    )  # fmt: skip
    assert query.action == "company.update"
    assert query.entity == "tenant_profile"
    assert query.user_id == USER
    assert query.since == datetime(2026, 12, 1, tzinfo=UTC)
    assert query.until == datetime(2026, 12, 7, 18, 29, 59, tzinfo=UTC)
    assert query.limit == 25


@pytest.mark.parametrize("limit", ["1", "50", str(MAX_LIMIT)])
def test_limit_boundaries_accepted(limit):
    assert parse(limit=limit).limit == int(limit)


# --- attack path ---


@pytest.mark.parametrize("name", ["tenant_id", "tenant", "order", "sort", "offset", "q", "id"])
def test_unknown_parameters_are_refused_so_tenant_id_cannot_be_chosen(name):
    assert rejects(name, [(name, "x")]).message == "is not an accepted parameter"


def test_a_repeated_parameter_is_refused():
    rejects("action", [("action", "a"), ("action", "b")])


@pytest.mark.parametrize("action", ["", "a b", "x;drop", "a" * 101, "über", "a/b", "'; --"])
def test_action_and_entity_charset(action):
    rejects("action", [("action", action)])
    rejects("entity", [("entity", action)])


@pytest.mark.parametrize("limit", ["0", "-1", str(MAX_LIMIT + 1), "abc", "1.5", "", "99999", "1e2"])
def test_limit_out_of_range_or_junk(limit):
    rejects("limit", [("limit", limit)])


@pytest.mark.parametrize("user", ["", "1", "not-a-uuid", "1 OR 1=1"])
def test_user_must_be_a_uuid(user):
    rejects("user", [("user", user)])


@pytest.mark.parametrize(
    "when",
    ["2026-12-01", "2026-12-01T00:00:00", "yesterday", "2026-13-01T00:00:00Z",
     "2026-02-30T00:00:00Z", "2026-12-01 00:00:00Z", ""],
)
def test_since_and_until_need_a_real_instant_with_an_offset(when):
    rejects("since", [("since", when)])
    rejects("until", [("until", when)])


def test_since_after_until_is_refused():
    rejects("since", [("since", "2026-12-08T00:00:00Z"), ("until", "2026-12-07T00:00:00Z")])


def test_errors_never_echo_the_submitted_value():
    for key, value in (("action", "SECRET-VALUE;x"), ("user", "SECRET-VALUE"),
                       ("limit", "SECRET-VALUE"), ("since", "SECRET-VALUE"),
                       ("cursor", "SECRET-VALUE")):  # fmt: skip
        with pytest.raises(AuditQueryError) as error:
            parse_audit_query([(key, value)])
        assert "SECRET-VALUE" not in str(error.value)


# --- cursors ---


def test_cursor_round_trip_keeps_microseconds():
    moment = datetime(2026, 12, 7, 3, 30, 0, 123456, tzinfo=UTC)
    event_id = uuid.uuid4()
    assert decode_cursor(encode_cursor(moment, event_id)) == (moment, event_id)
    assert parse(cursor=encode_cursor(moment, event_id)).cursor == (moment, event_id)


def test_cursor_is_url_safe():
    token = encode_cursor(datetime(2026, 12, 7, tzinfo=UTC), uuid.uuid4())
    assert all(c.isalnum() or c in "-_" for c in token)


def b64(obj) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")


@pytest.mark.parametrize(
    "cursor",
    ["", "!!!", "a" * 201, "e30", b64([]), b64({}), b64(["2026-12-07T00:00:00Z"]),
     b64(["2026-12-07T00:00:00", str(USER)]), b64(["2026-12-07T00:00:00Z", "nope"]),
     b64([1, 2]), b64(["x", "y"]), "%00"],
)
def test_forged_or_broken_cursors_are_refused(cursor):
    rejects("cursor", [("cursor", cursor)])


# --- audit context ---


def test_context_takes_the_ip_from_the_trusted_proxy_not_from_the_client():
    context = build_audit_context(
        peer="10.0.0.5", forwarded_for="6.6.6.6, 203.0.113.7",
        user_agent="curl/8", request_id="req-1", trusted_hops=1,
    )  # fmt: skip
    assert context.ip == "203.0.113.7"
    assert (context.user_agent, context.request_id) == ("curl/8", "req-1")


def test_user_agent_is_cleaned_and_truncated():
    assert clean_user_agent("Mozilla\x00/5.0\n\r") == "Mozilla/5.0"
    assert len(clean_user_agent("a" * 5000)) == MAX_USER_AGENT
    assert clean_user_agent("") is None
    assert clean_user_agent(None) is None
    assert clean_user_agent("\x00\x01") is None
