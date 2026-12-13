"""Audit recorder (same transaction as the change) and reader (keyset pagination), on PostgreSQL."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import ProgrammingError

from app.db import tenant_session
from app.models import AuditLog, Party
from app.security.audit import MAX_PAYLOAD_BYTES, list_events, prepare_payload, record_audit
from app.security.audit_query import AuditQuery, parse_audit_query
from app.security.context import AuditContext

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100


@dataclass(frozen=True)
class FakeIdentity:
    tenant_id: uuid.UUID
    user_id: uuid.UUID | None


def identity_of(tenant) -> FakeIdentity:
    return FakeIdentity(tenant.id, tenant.user_id)


def events(db, tenant, **filters):
    with tenant_session(tenant.id, engine=db.app_engine) as session:
        return list_events(session, tenant.id, AuditQuery(**filters))[0]


def count_events(db, tenant, action: str | None = None) -> int:
    with tenant_session(tenant.id, engine=db.app_engine) as session:
        query = select(func.count()).select_from(AuditLog)
        if action:
            query = query.where(AuditLog.action == action)
        return session.execute(query).scalar_one()


def party_notes(db, tenant):
    with tenant_session(tenant.id, engine=db.app_engine) as session:
        return session.execute(select(Party.notes).where(Party.id == tenant.party_id)).scalar_one()


def change_party(session, tenant, note: str) -> None:
    session.execute(update(Party).where(Party.id == tenant.party_id).values(notes=note))


# --- the event and the change commit together, or not at all ---


def test_the_change_and_its_event_are_saved_together(migrated_db, tenant_a):
    context = AuditContext(request_id="req-123", ip="203.0.113.7", user_agent="curl/8.0")
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        change_party(session, tenant_a, "called him")
        record_audit(
            session, identity=identity_of(tenant_a), action="party.update", entity="party",
            entity_id=tenant_a.party_id, before={"notes": None}, after={"notes": "called him"},
            context=context,
        )  # fmt: skip
    assert party_notes(migrated_db, tenant_a) == "called him"
    (event, *_) = events(migrated_db, tenant_a, action="party.update")
    assert event["user_id"] == str(tenant_a.user_id)
    assert event["entity"] == "party"
    assert event["entity_id"] == str(tenant_a.party_id)
    assert event["before"] == {"notes": None}
    assert event["after"] == {"notes": "called him"}
    assert event["request_id"] == "req-123"
    assert event["ip"] == "203.0.113.7"
    assert event["user_agent"] == "curl/8.0"


def test_a_failed_change_leaves_no_event_and_no_change(migrated_db, tenant_a):
    before_count = count_events(migrated_db, tenant_a)
    with pytest.raises(RuntimeError):
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            change_party(session, tenant_a, "should be rolled back")
            record_audit(session, identity=identity_of(tenant_a), action="party.update",
                         entity="party", entity_id=tenant_a.party_id)  # fmt: skip
            raise RuntimeError("the request fails after the event was added")
    assert count_events(migrated_db, tenant_a) == before_count
    assert party_notes(migrated_db, tenant_a) is None


def test_if_recording_fails_the_change_is_rolled_back_too(migrated_db, tenant_a):
    """Fail closed: no change without its event."""
    with pytest.raises(ValueError):
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            change_party(session, tenant_a, "must not stick")
            record_audit(session, identity=identity_of(tenant_a), action="bad action!",
                         entity="party")  # fmt: skip
    assert party_notes(migrated_db, tenant_a) is None


def test_an_event_that_the_database_rejects_also_rolls_back_the_change(migrated_db, tenant_a):
    other_tenants_user = uuid.uuid4()  # the composite foreign key refuses an unknown user
    with pytest.raises(Exception, match="foreign key|violates"):
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            change_party(session, tenant_a, "must not stick")
            record_audit(session, identity=FakeIdentity(tenant_a.id, other_tenants_user),
                         action="party.update", entity="party")  # fmt: skip
    assert party_notes(migrated_db, tenant_a) is None


def test_an_event_cannot_be_written_for_another_tenant(migrated_db, tenant_a, tenant_b):
    with pytest.raises(ProgrammingError) as error:
        with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
            record_audit(session, identity=FakeIdentity(tenant_b.id, None),
                         action="x.y", entity="party")  # fmt: skip
    assert "row-level security" in str(error.value)


def test_api_key_style_actor_without_a_user_is_recorded(migrated_db, tenant_a):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        record_audit(session, identity=FakeIdentity(tenant_a.id, None), action="sync.push",
                     entity="invoice")  # fmt: skip
    assert events(migrated_db, tenant_a, action="sync.push")[0]["user_id"] is None


# --- redaction at write time ---


def test_secrets_and_file_bytes_never_reach_the_table(migrated_db, tenant_a):
    secrets = ["hunter2-Password!", "tok_live_abcdef123456", "deadbeef" * 8]
    before = {"password": secrets[0], "profile": {"token": secrets[1], "name": "Acme"}}
    after = {"key_hash": secrets[2], "logo": PNG, "note": f"password={secrets[0]}",
             "items": [{"api_key": secrets[1]}]}  # fmt: skip
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        record_audit(session, identity=identity_of(tenant_a), action="x.redact", entity="thing",
                     before=before, after=after)  # fmt: skip
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        stored = session.execute(
            text("SELECT before::text || after::text FROM audit_log WHERE action = 'x.redact'")
        ).scalar_one()
    for secret in secrets:
        assert secret not in stored
    assert "PNG" not in stored  # the bytes are not there, only a size marker
    event = events(migrated_db, tenant_a, action="x.redact")[0]
    assert event["before"]["profile"]["name"] == "Acme"  # harmless data is kept
    assert event["after"]["logo"] == "[redacted]"


def test_file_bytes_under_any_key_are_reduced_to_a_size(migrated_db, tenant_a):
    assert prepare_payload({"upload": PNG}) == {"upload": {"redacted": "binary", "size": 108}}


def test_an_oversized_payload_is_replaced_by_a_marker():
    huge = {str(n): "x" * 1000 for n in range(MAX_PAYLOAD_BYTES // 1000 + 10)}
    marker = prepare_payload(huge)
    assert marker["truncated"] is True
    assert marker["size"] > MAX_PAYLOAD_BYTES
    assert "x" * 100 not in json.dumps(marker)


def test_one_huge_string_is_cut_not_stored_whole():
    cut = prepare_payload({"text": "x" * (MAX_PAYLOAD_BYTES + 10)})
    assert len(cut["text"]) < 2100 and cut["text"].endswith("[truncated]")


def test_the_input_objects_are_not_modified(migrated_db, tenant_a):
    after = {"password": "secret-value", "n": 1}
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        record_audit(session, identity=identity_of(tenant_a), action="x.copy", entity="thing",
                     after=after)  # fmt: skip
    assert after == {"password": "secret-value", "n": 1}


def test_an_invalid_ip_is_stored_as_nothing_not_as_junk(migrated_db, tenant_a):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        record_audit(session, identity=identity_of(tenant_a), action="x.ip", entity="thing",
                     context=AuditContext(ip="not-an-ip; DROP TABLE audit_log"))  # fmt: skip
    assert events(migrated_db, tenant_a, action="x.ip")[0]["ip"] is None


# --- reading: filters, tenant scoping, keyset pagination ---


def add_events(db, tenant, count: int, action: str = "bulk.add", entity: str = "thing") -> None:
    with tenant_session(tenant.id, engine=db.app_engine) as session:
        for _ in range(count):  # one transaction: every row has the SAME created_at
            record_audit(session, identity=identity_of(tenant), action=action, entity=entity)


def collect_all(db, tenant, limit: int, **filters) -> list[dict]:
    items, cursor, pages = [], None, 0
    while True:
        pairs = [("limit", str(limit))] + [(k, str(v)) for k, v in filters.items()]
        if cursor:
            pairs.append(("cursor", cursor))
        with tenant_session(tenant.id, engine=db.app_engine) as session:
            page, cursor = list_events(session, tenant.id, parse_audit_query(pairs))
        items.extend(page)
        pages += 1
        assert pages < 100
        if cursor is None:
            return items


def test_pagination_returns_every_event_once_in_order_even_with_identical_timestamps(
    migrated_db, tenant_a
):
    add_events(migrated_db, tenant_a, 120)  # same created_at for all 120
    add_events(migrated_db, tenant_a, 7, action="later.add")  # a later transaction
    items = collect_all(migrated_db, tenant_a, limit=25)
    ids = [item["id"] for item in items]
    assert len(ids) == len(set(ids))  # no duplicates across pages
    assert len(ids) == count_events(migrated_db, tenant_a)  # none skipped (incl. the fixture's)
    keys = [(item["created_at"], item["id"]) for item in items]
    assert keys == sorted(keys, reverse=True)  # newest first, id breaks ties
    assert [item["action"] for item in items[:7]] == ["later.add"] * 7


def test_the_last_page_has_no_cursor_and_a_full_page_exactly_at_the_end_is_handled(
    migrated_db, tenant_a
):
    add_events(migrated_db, tenant_a, 9, action="exact.add")
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        page, cursor = list_events(session, tenant_a.id, parse_audit_query(
            [("action", "exact.add"), ("limit", "9")]))  # fmt: skip
    assert len(page) == 9
    assert cursor is None  # exactly 9 exist: no phantom next page


def test_filters(migrated_db, tenant_a):
    add_events(migrated_db, tenant_a, 3, action="filter.one", entity="alpha")
    add_events(migrated_db, tenant_a, 2, action="filter.two", entity="beta")
    assert len(events(migrated_db, tenant_a, action="filter.one")) == 3
    assert len(events(migrated_db, tenant_a, entity="beta", action="filter.two")) == 2
    assert events(migrated_db, tenant_a, action="filter.none") == []
    assert len(events(migrated_db, tenant_a, action="filter.one", user_id=tenant_a.user_id)) == 3
    assert events(migrated_db, tenant_a, action="filter.one", user_id=uuid.uuid4()) == []


def test_date_range_filter(migrated_db, tenant_a):
    add_events(migrated_db, tenant_a, 2, action="range.add")
    now = datetime.now(UTC)
    inside = events(migrated_db, tenant_a, action="range.add",
                    since=now - timedelta(hours=1), until=now + timedelta(hours=1))  # fmt: skip
    assert len(inside) == 2
    assert events(migrated_db, tenant_a, action="range.add", until=now - timedelta(hours=1)) == []
    assert events(migrated_db, tenant_a, action="range.add", since=now + timedelta(hours=1)) == []


def test_a_tenant_never_sees_another_tenants_events(migrated_db, tenant_a, tenant_b):
    add_events(migrated_db, tenant_b, 5, action="secret.b")
    assert events(migrated_db, tenant_a, action="secret.b") == []
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        # even asking for B's tenant id explicitly finds nothing (row level security)
        assert list_events(session, tenant_b.id, AuditQuery(action="secret.b"))[0] == []
    assert all(item["action"] != "secret.b" for item in collect_all(migrated_db, tenant_a, 50))


def test_a_cursor_from_another_tenant_leaks_nothing(migrated_db, tenant_a, tenant_b):
    add_events(migrated_db, tenant_b, 3, action="b.only")
    with tenant_session(tenant_b.id, engine=migrated_db.app_engine) as session:
        _page, cursor = list_events(session, tenant_b.id, AuditQuery(limit=1))
    assert cursor is not None
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        page, _ = list_events(session, tenant_a.id, parse_audit_query([("cursor", cursor)]))
    assert all(item["action"] != "b.only" for item in page)


def test_events_cannot_be_edited_or_deleted_by_the_application_role(migrated_db, tenant_a):
    add_events(migrated_db, tenant_a, 1, action="immutable.add")
    for statement in (update(AuditLog).values(action="tampered"), text("DELETE FROM audit_log")):
        with pytest.raises(ProgrammingError):
            with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
                session.execute(statement)
    assert count_events(migrated_db, tenant_a, "immutable.add") == 1


def test_the_user_agent_column_exists_and_is_nullable(migrated_db, tenant_a):
    with tenant_session(tenant_a.id, engine=migrated_db.app_engine) as session:
        session.execute(insert(AuditLog).values(tenant_id=tenant_a.id, action="raw.add",
                                                entity="thing"))  # fmt: skip
    assert events(migrated_db, tenant_a, action="raw.add")[0]["user_agent"] is None
