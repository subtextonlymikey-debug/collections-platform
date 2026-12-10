"""auth: row level security for refresh_tokens and the two pre-login lookup functions

Before a request is authenticated no tenant is known, and row level security hides every row.
Two narrow SECURITY DEFINER functions solve that for exactly two lookups:

* auth_find_login_user(workspace slug, email): at most ONE user row, exact match only.
* auth_find_api_key(prefix): at most ONE api key row, exact match only.

Both: owned by the migration (owner) role, fixed search_path, no PUBLIC access, EXECUTE only for
app_runtime, return only the columns authentication needs, and cannot list anything.
Because row level security is FORCED on users and api_keys, the owner role also needs a SELECT
policy for the functions to see rows (it is not usable by app_runtime).

Revision ID: 0010_auth_rls_functions
Revises: 0009_auth_refresh_tokens
Create Date: 2026-12-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010_auth_rls_functions"
down_revision: str | None = "0009_auth_refresh_tokens"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = "app_runtime"
TENANT_CONDITION = "tenant_id = CAST(nullif(current_setting('app.tenant_id', true), '') AS uuid)"


def upgrade() -> None:
    # refresh_tokens: same isolation as every other tenant table
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON refresh_tokens TO {ROLE}")
    op.execute("ALTER TABLE refresh_tokens ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE refresh_tokens FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON refresh_tokens "
        f"USING ({TENANT_CONDITION}) WITH CHECK ({TENANT_CONDITION})"
    )

    # The functions run as the owner; under FORCED row level security the owner needs a policy.
    for table in ("users", "api_keys"):
        op.execute(
            f"""
            DO $$
            BEGIN
                EXECUTE format(
                    'CREATE POLICY auth_lookup_owner ON {table} FOR SELECT TO %I USING (true)',
                    current_user
                );
            END
            $$
            """
        )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION auth_find_login_user(p_workspace text, p_email text)
        RETURNS TABLE (
            user_id uuid,
            tenant_id uuid,
            password_hash text,
            role text,
            is_active boolean,
            tenant_status text,
            failed_login_count integer,
            locked_until timestamptz,
            must_change_password boolean,
            token_version integer
        )
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            SELECT u.id, u.tenant_id, u.password_hash, u.role, u.is_active, t.status,
                   u.failed_login_count, u.locked_until, u.must_change_password, u.token_version
              FROM public.tenants t
              JOIN public.users u ON u.tenant_id = t.id
             WHERE t.slug = p_workspace
               AND lower(u.email) = lower(p_email)
             LIMIT 1
        $$
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION auth_find_api_key(p_prefix text)
        RETURNS TABLE (
            key_id uuid,
            tenant_id uuid,
            data_source_id uuid,
            label text,
            key_hash text,
            scopes text[],
            expires_at timestamptz,
            revoked_at timestamptz,
            last_used_at timestamptz,
            tenant_status text
        )
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            SELECT k.id, k.tenant_id, k.data_source_id, k.label, k.key_hash, k.scopes,
                   k.expires_at, k.revoked_at, k.last_used_at, t.status
              FROM public.api_keys k
              JOIN public.tenants t ON t.id = k.tenant_id
             WHERE k.key_prefix = p_prefix
             LIMIT 1
        $$
        """
    )
    for signature in ("auth_find_login_user(text, text)", "auth_find_api_key(text)"):
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO {ROLE}")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS auth_find_api_key(text)")
    op.execute("DROP FUNCTION IF EXISTS auth_find_login_user(text, text)")
    for table in ("api_keys", "users"):
        op.execute(f"DROP POLICY IF EXISTS auth_lookup_owner ON {table}")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON refresh_tokens")
    op.execute("ALTER TABLE refresh_tokens NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE refresh_tokens DISABLE ROW LEVEL SECURITY")
