"""No phone, e-mail, GSTIN, name or note may appear in logs, errors or exceptions."""

from __future__ import annotations

import logging

import pytest
from sqlalchemy import text

from app.parties import service
from app.parties.errors import DatabaseRejected
from tests.auth_support import auth_env  # noqa: F401
from tests.db.party_support import (
    GSTIN,
    PHONE,
    PHONE_2,
    add_invoice,
    data_source,
    grant,
    ingest,
    make_party,
    merge,
    party_by_source,
    patch,
    si,
    sp,
    team,
)
from tests.db.test_auth_safety import logs  # noqa: F401

pytestmark = pytest.mark.db

NAME, EMAIL, NOTE = "Zebra Secret Traders", "zebra.secret@example.invalid", "zebra private note"
SECRETS = (NAME, "Zebra", EMAIL, NOTE, PHONE, PHONE_2, GSTIN)


@pytest.fixture(autouse=True)
def _mute_the_test_client_log():
    """httpx (the TEST client) logs every URL it requests, query string included. That is the
    test, not the app. The app's own logs are what this file checks."""
    client_log = logging.getLogger("httpx")
    before = client_log.level
    client_log.setLevel(logging.WARNING)
    yield
    client_log.setLevel(before)


def test_nothing_personal_reaches_the_logs_or_error_bodies(auth_env, logs):
    ws, tokens = team(auth_env)
    owner, staff, viewer = tokens["owner"], tokens["staff"], tokens["viewer"]
    bodies: list[str] = []

    def keep(response):
        bodies.append(response.text)
        return response

    party = make_party(auth_env, owner, NAME, phone=PHONE, email=EMAIL, gstin=GSTIN, notes=NOTE)
    pid = party["id"]
    twin = make_party(auth_env, owner, NAME, phone=PHONE)["id"]  # a duplicate on purpose
    keep(grant(auth_env, owner, pid))
    keep(patch(auth_env, owner, pid, {"phone": PHONE_2, "notes": NOTE + " 2"}, 2))
    keep(patch(auth_env, owner, pid, {"phone": "SECRET-" + PHONE}, 3))  # refused: 422
    keep(patch(auth_env, owner, pid, {"email": "not-" + EMAIL.replace("@", "")}, 3))  # 422
    keep(patch(auth_env, owner, pid, {"notes": NOTE}, 1))  # stale: 412
    keep(auth_env.request("POST", "/parties", owner, json={"name": NAME, "bad": PHONE}))
    keep(grant(auth_env, owner, pid, source=NAME))  # 422
    keep(auth_env.request("GET", f"/parties?q={NAME}&phone={PHONE}&gstin={GSTIN}", viewer))
    keep(auth_env.request("GET", f"/parties?q={NAME}&cursor={NAME}", viewer))  # 422
    keep(auth_env.request("GET", "/parties/duplicates", viewer))
    keep(auth_env.request("DELETE", f"/parties/{pid}", staff))
    keep(auth_env.request("POST", f"/parties/{pid}/restore", owner))
    keep(merge(auth_env, owner, pid, [twin]))
    keep(auth_env.request("POST", f"/parties/{pid}/opt-out", owner))

    source = data_source(auth_env, ws)
    keep_ingest = ingest(auth_env, ws, source, [sp("P1", name=NAME, phone=PHONE, email=EMAIL),
                                                si("I1", "P1"), sp("P2", name=NAME)])  # fmt: skip
    assert keep_ingest.created >= 2
    party_one = party_by_source(auth_env, ws, "P1")
    keep(grant(auth_env, owner, party_one))
    add_invoice(auth_env, ws, party_one)

    blob = "\n".join(logs.lines)
    assert logs.lines, "the collector saw nothing: the test would prove nothing"
    for secret in SECRETS:
        assert secret not in blob, f"{secret!r} leaked into the logs"
    for body in bodies:
        assert "Traceback" not in body and "SELECT" not in body and "INSERT" not in body


def test_error_responses_never_echo_what_was_sent(auth_env, logs):
    ws, tokens = team(auth_env)
    owner = tokens["owner"]
    pid = make_party(auth_env, owner, "Plain Name", phone=PHONE)["id"]
    sent = "SECRETVALUE-9876543210"
    attempts = [
        auth_env.request("POST", "/parties", owner, json={"name": "A", "phone": sent}),
        auth_env.request("POST", "/parties", owner, json={"name": "A", "email": sent}),
        auth_env.request("POST", "/parties", owner, json={"name": "A", "gstin": sent}),
        auth_env.request("POST", "/parties", owner, json={"name": "A", "tags": [sent * 10]}),
        patch(auth_env, owner, pid, {"credit_days": sent}, 1),
        patch(auth_env, owner, pid, {"language": sent}, 1),
        grant(auth_env, owner, pid, source=sent),
        grant(auth_env, owner, pid, at=sent),
        auth_env.request("GET", f"/parties?q={sent}x&limit={sent}", owner),
        auth_env.request("GET", f"/parties?phone={sent}", owner),
        auth_env.request("GET", f"/parties?cursor={sent}", owner),
        auth_env.request("GET", f"/parties/duplicates?reason={sent}", owner),
    ]
    for response in attempts:
        assert response.status_code == 422, response.text
        assert sent not in response.text and "SECRETVALUE" not in response.text
    assert "SECRETVALUE" not in "\n".join(logs.lines)


def test_a_database_error_is_replaced_by_a_fixed_unchained_error(auth_env):
    ws, tokens = team(auth_env)
    source = data_source(auth_env, ws, "manual")

    def break_a_check(session):
        session.execute(
            text("INSERT INTO parties (tenant_id, data_source_id, name, phone_e164) "
                 "VALUES (:t, :s, 'Secret Traders', 'not-a-phone-number')"),
            {"t": ws.tenant_id, "s": source},
        )

    with pytest.raises(DatabaseRejected) as caught:
        service.transact(auth_env.database.app_engine, ws.tenant_id, break_a_check)
    error = caught.value
    assert error.status_code == 422 and error.code == "database_rejected"
    assert error.__cause__ is None and error.__context__ is None  # nothing chained
    assert "Secret" not in str(error) and "not-a-phone" not in str(error)
