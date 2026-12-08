"""The two SECURITY DEFINER lookup functions: exact matches only, no listing, locked down."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from tests.auth_support import auth_env  # noqa: F401

pytestmark = pytest.mark.db

FIND_USER = "SELECT * FROM auth_find_login_user(:w, :e)"
FIND_KEY = "SELECT * FROM auth_find_api_key(:p)"


@pytest.fixture
def world(auth_env):
    """Two workspaces, each with an owner, plus one API key in the first."""
    a, b = auth_env.workspace("alpha-co"), auth_env.workspace("beta-co")
    token = auth_env.token(a)
    response = auth_env.request(
        "POST", "/api-keys", token, json={"name": "k", "scopes": ["api:read"]}
    )
    return auth_env, a, b, response.json()


def run(env, sql, **params):
    """Run as the restricted application role with NO tenant set (like the login request)."""
    engine = env.service.engine
    with engine.connect() as connection:
        return connection.execute(text(sql), params).mappings().all()


def test_login_lookup_finds_exactly_one_matching_user(world):
    env, a, _, _ = world
    rows = run(env, FIND_USER, w="alpha-co", e=a.email)
    assert len(rows) == 1
    row = rows[0]
    assert row["user_id"] == a.user_id and row["tenant_id"] == a.tenant_id
    assert row["role"] == "owner" and row["is_active"] is True and row["tenant_status"] == "active"
    assert row["password_hash"].startswith("$argon2id$")
    assert row["failed_login_count"] == 0 and row["locked_until"] is None


def test_login_lookup_is_case_insensitive_on_email_only(world):
    env, a, _, _ = world
    assert len(run(env, FIND_USER, w="alpha-co", e=a.email.upper())) == 1
    assert run(env, FIND_USER, w="ALPHA-CO", e=a.email) == []


@pytest.mark.parametrize(
    ("workspace", "email"),
    [
        ("alpha", "owner@alpha-co.invalid"),  # prefix of the workspace
        ("alpha-co", "owner@alpha"),  # prefix of the e-mail
        ("alpha-co", "owner@alpha-co.invalid "),  # trailing space
        ("alpha-co", "owner@alpha-co.invali"),  # near miss
        ("alpha-co", "owner@beta-co.invalid"),  # another tenant's user
        ("beta-co", "owner@alpha-co.invalid"),  # right user, wrong workspace
        ("%", "%"),  # SQL wildcards are plain characters
        ("alpha-co", "%"),
        ("alpha-co", "%@alpha-co.invalid"),
        ("alpha-co", "owner@alpha-co._nvalid"),
        ("", ""),
        ("alpha-co", ""),
    ],
)
def test_login_lookup_returns_nothing_for_near_misses_and_wildcards(world, workspace, email):
    env, *_ = world
    assert run(env, FIND_USER, w=workspace, e=email) == []


def test_login_lookup_with_nulls_returns_nothing(world):
    env, *_ = world
    assert run(env, "SELECT * FROM auth_find_login_user(NULL, NULL)") == []
    assert run(env, "SELECT * FROM auth_find_login_user('alpha-co', NULL)") == []


def test_login_lookup_can_never_return_more_than_one_row(world):
    env, a, _, _ = world
    token = env.token(a)
    for index in range(5):  # many users in the workspace; a lookup still yields one row at most
        env.request("POST", "/users", token, json={
            "name": "u", "email": f"user{index}@alpha-co.invalid", "role": "viewer",
            "temporary_password": "Temporary-Pass-Word-1"})  # fmt: skip
    assert len(run(env, FIND_USER, w="alpha-co", e="user3@alpha-co.invalid")) == 1
    sql = "SELECT count(*) AS n FROM auth_find_login_user('alpha-co', 'user3@alpha-co.invalid')"
    assert run(env, sql)[0]["n"] == 1


def test_api_key_lookup_is_exact_and_returns_one_row(world):
    env, a, _, created = world
    rows = run(env, FIND_KEY, p=created["prefix"])
    assert len(rows) == 1
    row = rows[0]
    assert row["tenant_id"] == a.tenant_id and row["scopes"] == ["api:read"]
    assert row["key_hash"] != created["key"] and len(row["key_hash"]) == 64
    assert row["revoked_at"] is None and row["tenant_status"] == "active"


@pytest.mark.parametrize("probe", ["", "%", "_", "________", "abcdefg", "ZZZZZZZZ", " "])
def test_api_key_lookup_returns_nothing_for_wildcards_and_near_misses(world, probe):
    env, *_ = world
    assert run(env, FIND_KEY, p=probe) == []


def test_api_key_lookup_rejects_a_truncated_or_extended_prefix(world):
    env, _, _, created = world
    prefix = created["prefix"]
    assert run(env, FIND_KEY, p=prefix[:-1]) == []
    assert run(env, FIND_KEY, p=prefix + "0") == []
    assert run(env, FIND_KEY, p=prefix.upper() + "x") == []


def test_the_functions_cannot_be_used_to_list_anything(world):
    env, *_ = world
    # Only two arguments (workspace, e-mail) or one (prefix) exist; there is no list variant.
    functions = run(
        env,
        "SELECT proname, pronargs, proretset FROM pg_proc "
        "WHERE proname LIKE 'auth\\_find\\_%' ORDER BY proname",
    )
    assert [(f["proname"], f["pronargs"]) for f in functions] == [
        ("auth_find_api_key", 1),
        ("auth_find_login_user", 2),
    ]


def test_without_the_function_the_runtime_role_still_sees_no_users(world):
    env, *_ = world
    assert run(env, "SELECT count(*) AS n FROM users")[0]["n"] == 0
    assert run(env, "SELECT count(*) AS n FROM api_keys")[0]["n"] == 0
    assert run(env, "SELECT count(*) AS n FROM refresh_tokens")[0]["n"] == 0


def test_functions_are_security_definer_with_a_fixed_search_path(world):
    env, *_ = world
    rows = env.owner_sql(
        "SELECT proname, prosecdef, proconfig::text, pg_get_userbyid(proowner) "
        "FROM pg_proc WHERE proname LIKE 'auth\\_find\\_%' ORDER BY proname"
    )
    assert len(rows) == 2
    owner = env.owner_sql("SELECT current_user")[0][0]
    for name, definer, config, function_owner in rows:
        assert definer is True, name
        assert "search_path=pg_catalog, public" in config, name
        assert function_owner == owner, name


def test_only_the_runtime_role_can_execute_the_functions(world):
    env, *_ = world
    rows = env.owner_sql(
        "SELECT routine_name, grantee FROM information_schema.routine_privileges "
        "WHERE routine_name LIKE 'auth\\_find\\_%' AND privilege_type = 'EXECUTE'"
    )
    grantees = {(name, grantee) for name, grantee in rows}
    assert ("auth_find_login_user", "PUBLIC") not in grantees
    assert ("auth_find_api_key", "PUBLIC") not in grantees
    assert ("auth_find_login_user", "app_runtime") in grantees
    assert ("auth_find_api_key", "app_runtime") in grantees
    assert env.owner_sql(
        "SELECT has_function_privilege('app_runtime', 'auth_find_api_key(text)', 'EXECUTE')"
    )[0][0]


def test_a_search_path_attack_cannot_redirect_the_function(world):
    env, a, *_ = world
    with env.service.engine.begin() as connection:
        connection.execute(text("SET LOCAL search_path = pg_temp, public"))
        rows = connection.execute(text(FIND_USER), {"w": "alpha-co", "e": a.email}).all()
    assert len(rows) == 1  # the function pins its own search_path (pg_temp cannot shadow tables)
