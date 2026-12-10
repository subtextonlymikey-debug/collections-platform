"""Nothing secret may ever appear in logs, error responses, audit rows or API output."""

from __future__ import annotations

import json
import logging

import pytest

from tests.auth_support import DEFAULT_PASSWORD, auth_env  # noqa: F401
from tests.db.test_auth_api import NEW_PASSWORD, WRONG, create_user, login_as, make_key

pytestmark = pytest.mark.db

TEMP = "Temporary-Pass-Word-1"


class Collector(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        from app.logging_config import JsonFormatter

        self.lines.append(JsonFormatter("test", "local", "dev").format(record))


@pytest.fixture
def logs():
    collector = Collector()
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(collector)
    root.setLevel(logging.DEBUG)
    yield collector
    root.removeHandler(collector)
    root.setLevel(old_level)


def test_no_secret_appears_in_logs_responses_or_audit_rows(auth_env, logs):
    ws = auth_env.workspace()
    secrets_seen: set[str] = {DEFAULT_PASSWORD, NEW_PASSWORD, WRONG, TEMP, "tiny-pw"}

    # --- exercise every secret-handling path ---
    auth_env.login(ws, WRONG)
    login = auth_env.login(ws).json()
    owner, refresh = login["access_token"], login["refresh_token"]
    secrets_seen |= {owner, refresh}
    rotated = auth_env.request("POST", "/auth/refresh", json={"refresh_token": refresh}).json()
    secrets_seen |= {rotated["access_token"], rotated["refresh_token"]}
    auth_env.request("POST", "/auth/refresh", json={"refresh_token": refresh})  # reuse -> revoke
    owner = auth_env.token(ws)
    secrets_seen.add(owner)
    _, email, temp = create_user(auth_env, owner, "staff", TEMP)
    auth_env.request("POST", "/users", owner, json={
        "name": "n", "email": "n@acme.invalid", "role": "viewer",
        "temporary_password": "tiny-pw"})  # fmt: skip
    created = make_key(auth_env, owner)
    secrets_seen.add(created["key"])
    secrets_seen.add(created["key"].split("_", 2)[2])
    auth_env.request("GET", "/agent/whoami", created["key"])
    auth_env.request("GET", "/agent/whoami", created["key"][:-3] + "xxx")
    auth_env.request("POST", "/auth/change-password", owner, json={
        "current_password": WRONG, "new_password": NEW_PASSWORD})  # fmt: skip
    auth_env.request("POST", "/auth/change-password", owner, json={
        "current_password": DEFAULT_PASSWORD, "new_password": "short"})  # fmt: skip
    changed = auth_env.request("POST", "/auth/change-password", owner, json={
        "current_password": DEFAULT_PASSWORD, "new_password": NEW_PASSWORD})  # fmt: skip
    secrets_seen.add(changed.json()["access_token"])
    login_as(auth_env, ws, email, temp)

    # stored values that must also never leak
    hashes = {row[0] for row in auth_env.owner_sql("SELECT password_hash FROM users")}
    hashes |= {row[0] for row in auth_env.owner_sql("SELECT token_hash FROM refresh_tokens")}
    hashes |= {row[0] for row in auth_env.owner_sql("SELECT key_hash FROM api_keys")}
    assert hashes and all(len(h) >= 40 for h in hashes)

    haystacks = {
        "logs": "\n".join(logs.lines),
        "audit_log": json.dumps(
            [list(map(str, row)) for row in auth_env.owner_sql("SELECT * FROM audit_log")]
        ),
    }
    for name, text_ in haystacks.items():
        for secret in secrets_seen | hashes:
            assert secret not in text_, f"a secret leaked into {name}"
    # responses may contain the access/refresh tokens they were issued (that is their purpose) but
    # never a password, a password hash, a token hash or an API key hash.
    bodies = "\n".join(auth_env.responses)
    for forbidden in {DEFAULT_PASSWORD, NEW_PASSWORD, WRONG, TEMP, "tiny-pw"} | hashes:
        assert forbidden not in bodies, "a password or hash leaked into a response"
    assert "argon2" not in bodies and "password_hash" not in bodies and "key_hash" not in bodies
    assert logs.lines, "the test must have captured log lines"


def test_error_responses_never_expose_internals(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    responses = [
        auth_env.request("GET", "/nope"),
        auth_env.request(
            "POST", "/auth/login", content="not json", headers={"content-type": "application/json"}
        ),
        auth_env.request("POST", "/users", owner, json={"role": 5}),
        auth_env.request("GET", "/users/not-a-uuid", owner),
        auth_env.request("PATCH", "/users/not-a-uuid", owner, json={}),
        auth_env.request("GET", "/auth/me"),
        auth_env.request("GET", "/auth/me", "garbage"),
    ]
    for response in responses:
        assert response.status_code >= 400
        body = response.json()
        assert set(body) == {"error"} and set(body["error"]) == {"code", "message"}
        flat = json.dumps(body).lower()
        for leak in ("traceback", "sqlalchemy", "psycopg", "select ", "insert ", "/app/"):
            assert leak not in flat


def test_every_auth_response_is_marked_no_store(auth_env):
    ws = auth_env.workspace()
    owner = auth_env.token(ws)
    for method, path in [
        ("GET", "/auth/me"), ("GET", "/auth/sessions"), ("GET", "/users"), ("GET", "/api-keys"),
        ("GET", "/agent/whoami"), ("POST", "/auth/login"),
    ]:  # fmt: skip
        response = auth_env.request(method, path, owner, json={} if method == "POST" else None)
        assert response.headers["cache-control"] == "no-store", path


def test_request_id_is_in_the_auth_event_logs(auth_env, logs):
    ws = auth_env.workspace()
    auth_env.request("POST", "/auth/login", headers={"X-Request-ID": "trace-me-123"}, json={
        "workspace": ws.slug, "email": ws.email, "password": ws.password})  # fmt: skip
    events = [json.loads(line) for line in logs.lines if '"auth.login"' in line]
    assert events and events[0]["request_id"] == "trace-me-123"
    audit = auth_env.owner_sql("SELECT request_id FROM audit_log WHERE action = 'auth.login'")
    assert audit[0][0] == "trace-me-123"
