"""A throwaway write route proves the recorder end to end over HTTP, including rollback, and GET
/audit is exercised through its router with a fake identity (no P3 code)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.db import tenant_session
from app.models import Party
from app.security.audit import record_audit
from app.security.audit_routes import create_audit_router
from app.security.context import build_audit_context
from app.security.errors import SecurityError
from app.security.install import _security_error_handler


@dataclass(frozen=True)
class FakeIdentity:
    tenant_id: uuid.UUID
    user_id: uuid.UUID | None


def build_app(db, identity: FakeIdentity) -> TestClient:
    app = FastAPI()
    app.add_exception_handler(SecurityError, _security_error_handler)

    def current_identity() -> FakeIdentity:  # stands in for P3's require("...")
        return identity

    @app.post("/throwaway/{party_id}")
    def change(party_id: uuid.UUID, request: Request, fail: bool = False,
               who: FakeIdentity = Depends(current_identity)) -> dict:  # fmt: skip
        context = build_audit_context(
            peer=request.client.host if request.client else None,
            forwarded_for=request.headers.get("x-forwarded-for"),
            user_agent=request.headers.get("user-agent"),
            request_id=request.headers.get("x-request-id"),
            trusted_hops=1,
        )
        with tenant_session(who.tenant_id, engine=db.app_engine) as session:
            session.execute(update(Party).where(Party.id == party_id).values(notes="via http"))
            record_audit(
                session, identity=who, action="party.update", entity="party",
                entity_id=party_id, after={"notes": "via http"}, context=context,
            )  # fmt: skip
            if fail:
                raise RuntimeError("the handler fails after recording the event")
        return {"ok": True}

    app.include_router(create_audit_router(current_identity, engine=db.app_engine))
    return TestClient(app, raise_server_exceptions=False)


def notes(db, tenant) -> str | None:
    with tenant_session(tenant.id, engine=db.app_engine) as session:
        return session.execute(select(Party.notes).where(Party.id == tenant.party_id)).scalar_one()


def test_a_successful_request_leaves_the_change_and_one_event_visible_through_get_audit(
    migrated_db, tenant_a
):
    client = build_app(migrated_db, FakeIdentity(tenant_a.id, tenant_a.user_id))
    response = client.post(
        f"/throwaway/{tenant_a.party_id}",
        headers={"X-Request-ID": "req-abc", "User-Agent": "demo/1.0",
                 "X-Forwarded-For": "6.6.6.6, 203.0.113.7"},
    )  # fmt: skip
    assert response.status_code == 200
    assert notes(migrated_db, tenant_a) == "via http"

    listed = client.get("/audit", params={"action": "party.update"})
    assert listed.status_code == 200
    (event,) = listed.json()["items"]
    assert event["entity_id"] == str(tenant_a.party_id)
    assert event["after"] == {"notes": "via http"}
    assert event["request_id"] == "req-abc"
    assert event["user_agent"] == "demo/1.0"
    assert event["ip"] == "203.0.113.7"  # the proxy-appended address, never the forged "6.6.6.6"
    assert listed.json()["next_cursor"] is None
    assert listed.headers["cache-control"] != "public"


def test_a_request_that_fails_leaves_no_event_and_no_change(migrated_db, tenant_a):
    client = build_app(migrated_db, FakeIdentity(tenant_a.id, tenant_a.user_id))
    response = client.post(f"/throwaway/{tenant_a.party_id}", params={"fail": "true"})
    assert response.status_code == 500
    assert notes(migrated_db, tenant_a) is None
    assert client.get("/audit", params={"action": "party.update"}).json()["items"] == []


def test_get_audit_is_tenant_scoped(migrated_db, tenant_a, tenant_b):
    client_a = build_app(migrated_db, FakeIdentity(tenant_a.id, tenant_a.user_id))
    client_b = build_app(migrated_db, FakeIdentity(tenant_b.id, tenant_b.user_id))
    assert client_b.post(f"/throwaway/{tenant_b.party_id}").status_code == 200
    assert client_a.get("/audit", params={"action": "party.update"}).json()["items"] == []
    assert len(client_b.get("/audit", params={"action": "party.update"}).json()["items"]) == 1


def test_get_audit_paginates_with_a_cursor(migrated_db, tenant_a):
    client = build_app(migrated_db, FakeIdentity(tenant_a.id, tenant_a.user_id))
    for _ in range(5):
        client.post(f"/throwaway/{tenant_a.party_id}")
    seen, cursor = [], None
    for _ in range(10):
        params = {"action": "party.update", "limit": "2"} | ({"cursor": cursor} if cursor else {})
        body = client.get("/audit", params=params).json()
        seen.extend(item["id"] for item in body["items"])
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert len(seen) == len(set(seen)) == 5


@pytest.mark.parametrize(
    "query",
    ["tenant_id=x", "limit=0", "limit=201", "user=nope", "since=2026-12-01",
     "cursor=forged", "action=a;b", "action=a&action=b"],
)
def test_bad_get_audit_queries_are_422_in_the_standard_shape_without_echo(
    migrated_db, tenant_a, query
):
    client = build_app(migrated_db, FakeIdentity(tenant_a.id, tenant_a.user_id))
    response = client.get(f"/audit?{query}")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert "forged" not in response.text
