"""Authentication, sessions, user management and API keys.

Every function that touches tenant data runs inside ``tenant_session`` (row level security).
The only code that runs before a tenant is known are the two narrow database lookup functions.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import insert, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.errors import (
    ApiError,
    Conflict,
    Forbidden,
    InvalidCredentials,
    InvalidRefreshToken,
    InvalidToken,
    NotFound,
    WeakPassword,
)
from app.auth.models import API_KEYS, USERS, RefreshToken
from app.auth.passwords import PasswordPolicyError, PasswordService, validate_password
from app.auth.permissions import API_KEY_SCOPES, ROLE_RANK, ROLES, can_assign_role
from app.auth.principals import ApiKeyPrincipal
from app.auth.tokens import (
    TokenService,
    generate_api_key,
    generate_refresh_token,
    hash_api_key,
    hash_refresh_token,
    keys_match,
    parse_api_key,
    parse_refresh_token,
)
from app.config import Settings
from app.db import get_engine, tenant_session
from app.models import (
    ApiKey,
    AuditLog,
    DataSource,
    Tenant,
    TenantProfile,
    TenantSettings,
    User,
)
from app.request_context import get_request_id

logger = logging.getLogger("app.auth.events")

MAX_USER_AGENT = 200


@dataclass(frozen=True)
class ClientInfo:
    ip: str | None = None
    user_agent: str | None = None

    def clean(self) -> ClientInfo:
        ip = (self.ip or "")[:64] or None
        agent = (self.user_agent or "")[:MAX_USER_AGENT] or None
        return ClientInfo(ip, agent)


@dataclass(frozen=True)
class SessionTokens:
    access_token: str
    expires_in: int
    refresh_token: str
    user: dict[str, Any]


def user_dict(user: User, must_change_password: bool) -> dict[str, Any]:
    """Public view of a user. Never includes the password hash."""
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "role": user.role,
        "is_active": user.is_active,
        "must_change_password": must_change_password,
        "last_login_at": user.last_login_at,
        "created_at": user.created_at,
    }


def api_key_dict(key: ApiKey, expires_at: datetime | None) -> dict[str, Any]:
    """Public view of an API key: prefix only, never the key or its hash."""
    return {
        "id": key.id,
        "name": key.label,
        "prefix": key.key_prefix,
        "scopes": list(key.scopes),
        "data_source_id": key.data_source_id,
        "expires_at": expires_at,
        "revoked_at": key.revoked_at,
        "last_used_at": key.last_used_at,
        "created_at": key.created_at,
    }


def record_event(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    action: str,
    entity: str,
    user_id: uuid.UUID | None = None,
    entity_id: uuid.UUID | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    client: ClientInfo | None = None,
) -> None:
    """Write a security event to audit_log and to the structured log (request id included).
    ``before``/``after`` must never contain passwords, tokens, keys or hashes."""
    client = client or ClientInfo()
    session.add(
        AuditLog(
            tenant_id=tenant_id,
            user_id=user_id,
            action=action,
            entity=entity,
            entity_id=entity_id,
            before=before,
            after=after,
            ip=client.ip,
            request_id=get_request_id(),
        )
    )
    logger.info(
        action,
        extra={
            "event": action,
            "tenant_id": str(tenant_id),
            "user_id": str(user_id) if user_id else None,
            "entity": entity,
            "ip": client.ip,
        },
    )


class AuthService:
    def __init__(
        self,
        settings: Settings,
        passwords: PasswordService,
        tokens: TokenService,
        engine: Engine | None = None,
    ) -> None:
        self.settings = settings
        self.passwords = passwords
        self.tokens = tokens
        self._engine = engine

    @property
    def engine(self) -> Engine:
        return self._engine or get_engine()

    # ----- login ----------------------------------------------------------------------------

    def _find_login_user(self, workspace: str, email: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                text("SELECT * FROM auth_find_login_user(:workspace, :email)"),
                {"workspace": workspace, "email": email},
            ).mappings().first()
        return dict(row) if row else None

    def _register_failure(self, session: Session, user_id: uuid.UUID) -> None:
        session.execute(
            text(
                """
                UPDATE users SET
                  failed_login_count = n.cnt,
                  locked_until = CASE WHEN n.cnt >= :max_failures
                                      THEN now() + (:lock_minutes * interval '1 minute') END
                FROM (SELECT CASE WHEN locked_until IS NOT NULL AND locked_until <= now()
                                  THEN 1 ELSE failed_login_count + 1 END AS cnt
                        FROM users WHERE id = :uid) AS n
                WHERE users.id = :uid
                """
            ),
            {
                "uid": user_id,
                "max_failures": self.settings.login_max_failures,
                "lock_minutes": self.settings.login_lock_minutes,
            },
        )

    def _new_refresh_token(
        self, session: Session, user: User, family_id: uuid.UUID, client: ClientInfo,
        started_at: datetime,
    ) -> str:
        raw = generate_refresh_token(user.tenant_id)
        session.add(
            RefreshToken(
                tenant_id=user.tenant_id,
                user_id=user.id,
                family_id=family_id,
                token_hash=hash_refresh_token(raw),
                session_started_at=started_at,
                ip=client.ip,
                user_agent=client.user_agent,
                expires_at=datetime.now(UTC) + timedelta(days=self.settings.refresh_token_ttl_days),
            )
        )
        session.flush()
        return raw

    def _access_token(
        self, user: User, token_version: int, family_id: uuid.UUID
    ) -> str:
        return self.tokens.issue_access_token(
            user_id=user.id,
            tenant_id=user.tenant_id,
            role=user.role,
            session_id=family_id,
            token_version=token_version,
        )

    @staticmethod
    def _auth_state(session: Session, user_id: uuid.UUID) -> tuple[int, bool]:
        """(token_version, must_change_password): P3 columns on the P2 users table (Core access)."""
        row = session.execute(
            select(USERS.c.token_version, USERS.c.must_change_password).where(
                USERS.c.id == user_id
            )
        ).one()
        return row.token_version, row.must_change_password

    def login(self, workspace: str, email: str, password: str, client: ClientInfo) -> SessionTokens:
        client = client.clean()
        row = self._find_login_user(workspace.strip(), email.strip())
        if row is None:
            self.passwords.dummy_verify(password)
            logger.info(
                "auth.login_failed",
                extra={"event": "auth.login_failed", "reason": "unknown_account", "ip": client.ip},
            )
            raise InvalidCredentials()

        now = datetime.now(UTC)
        locked = row["locked_until"] is not None and row["locked_until"] > now
        if row["password_hash"]:
            password_ok = self.passwords.verify(row["password_hash"], password)
        else:
            self.passwords.dummy_verify(password)
            password_ok = False

        usable = bool(row["is_active"]) and row["tenant_status"] == "active"
        if not (password_ok and not locked and usable):
            reason = (
                "locked" if locked else "wrong_password" if not password_ok else "account_disabled"
            )
            with tenant_session(row["tenant_id"], engine=self.engine) as session:
                if not locked and not password_ok:
                    self._register_failure(session, row["user_id"])
                record_event(
                    session,
                    tenant_id=row["tenant_id"],
                    user_id=row["user_id"],
                    action="auth.login_failed",
                    entity="user",
                    entity_id=row["user_id"],
                    after={"reason": reason},
                    client=client,
                )
            raise InvalidCredentials()

        with tenant_session(row["tenant_id"], engine=self.engine) as session:
            user = session.get(User, row["user_id"])
            if user is None:  # deleted between lookup and now
                raise InvalidCredentials()
            session.execute(
                update(USERS)
                .where(USERS.c.id == user.id)
                .values(failed_login_count=0, locked_until=None)
            )
            user.last_login_at = now
            if row["password_hash"] and self.passwords.needs_rehash(row["password_hash"]):
                user.password_hash = self.passwords.hash(password)
            family_id = uuid.uuid4()
            refresh = self._new_refresh_token(session, user, family_id, client, now)
            record_event(
                session,
                tenant_id=user.tenant_id,
                user_id=user.id,
                action="auth.login",
                entity="user",
                entity_id=user.id,
                client=client,
            )
            return SessionTokens(
                self._access_token(user, row["token_version"], family_id),
                self.tokens.ttl_seconds,
                refresh,
                user_dict(user, row["must_change_password"]),
            )

    # ----- refresh, logout ------------------------------------------------------------------

    def _revoke_family(self, session: Session, family_id: uuid.UUID) -> None:
        session.execute(
            text(
                "UPDATE refresh_tokens SET revoked_at = now() "
                "WHERE family_id = :family AND revoked_at IS NULL"
            ),
            {"family": family_id},
        )

    def refresh(self, raw_token: str, client: ClientInfo) -> SessionTokens:
        client = client.clean()
        tenant_id = parse_refresh_token(raw_token)
        if tenant_id is None:
            raise InvalidRefreshToken()
        result: SessionTokens | None = None
        with tenant_session(tenant_id, engine=self.engine) as session:
            row = session.execute(
                select(RefreshToken)
                .where(RefreshToken.token_hash == hash_refresh_token(raw_token))
                .with_for_update()
            ).scalar_one_or_none()
            now = datetime.now(UTC)
            if row is None or row.revoked_at is not None or row.expires_at <= now:
                pass  # unknown, already revoked or expired: nothing to change
            elif row.rotated_at is not None:
                # An already-used token came back: assume it was stolen, kill the whole family.
                self._revoke_family(session, row.family_id)
                record_event(
                    session,
                    tenant_id=tenant_id,
                    user_id=row.user_id,
                    action="auth.refresh_reuse_detected",
                    entity="session",
                    entity_id=row.family_id,
                    client=client,
                )
            else:
                user = session.get(User, row.user_id)
                tenant = session.get(Tenant, tenant_id)
                inactive = user is None or not user.is_active
                if inactive or tenant is None or tenant.status != "active":
                    self._revoke_family(session, row.family_id)
                else:
                    row.rotated_at = now
                    row.last_used_at = now
                    new_raw = self._new_refresh_token(
                        session, user, row.family_id, client, row.session_started_at
                    )
                    version, must_change = self._auth_state(session, user.id)
                    result = SessionTokens(
                        self._access_token(user, version, row.family_id),
                        self.tokens.ttl_seconds,
                        new_raw,
                        user_dict(user, must_change),
                    )
        if result is None:
            raise InvalidRefreshToken()
        return result

    def logout(self, tenant_id: uuid.UUID, user_id: uuid.UUID, session_id: uuid.UUID,
               client: ClientInfo) -> None:
        with tenant_session(tenant_id, engine=self.engine) as session:
            self._revoke_family(session, session_id)
            record_event(session, tenant_id=tenant_id, user_id=user_id, action="auth.logout",
                         entity="session", entity_id=session_id, client=client.clean())

    def revoke_all_sessions(
        self, session: Session, user_id: uuid.UUID, *, keep: uuid.UUID | None = None
    ) -> None:
        session.execute(
            text(
                "UPDATE refresh_tokens SET revoked_at = now() WHERE user_id = :uid "
                "AND revoked_at IS NULL AND (CAST(:keep AS uuid) IS NULL OR family_id <> :keep)"
            ),
            {"uid": user_id, "keep": keep},
        )

    def logout_all(self, tenant_id: uuid.UUID, user_id: uuid.UUID, client: ClientInfo) -> None:
        with tenant_session(tenant_id, engine=self.engine) as session:
            self.revoke_all_sessions(session, user_id)
            record_event(session, tenant_id=tenant_id, user_id=user_id,
                         action="auth.logout_all", entity="user", entity_id=user_id,
                         client=client.clean())

    def list_sessions(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> list[dict[str, Any]]:
        with tenant_session(tenant_id, engine=self.engine) as session:
            rows = session.scalars(
                select(RefreshToken)
                .where(
                    RefreshToken.user_id == user_id,
                    RefreshToken.rotated_at.is_(None),
                    RefreshToken.revoked_at.is_(None),
                    RefreshToken.expires_at > datetime.now(UTC),
                )
                .order_by(RefreshToken.session_started_at.desc())
            ).all()
            return [
                {
                    "id": r.family_id,
                    "started_at": r.session_started_at,
                    "last_used_at": r.last_used_at,
                    "ip": r.ip,
                    "user_agent": r.user_agent,
                }
                for r in rows
            ]

    # ----- password -------------------------------------------------------------------------

    def check_new_password(self, password: str, email: str | None) -> None:
        try:
            validate_password(password, email=email, min_length=self.settings.password_min_length)
        except PasswordPolicyError as error:
            raise WeakPassword(str(error)) from None

    def change_password(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID, session_id: uuid.UUID,
        current: str, new: str, client: ClientInfo,
    ) -> SessionTokens:
        client = client.clean()
        wrong = False
        result: SessionTokens | None = None
        with tenant_session(tenant_id, engine=self.engine) as session:
            user = session.execute(
                select(User).where(User.id == user_id).with_for_update()
            ).scalar_one_or_none()
            if user is None:
                raise InvalidToken()
            state = session.execute(
                select(USERS.c.locked_until, USERS.c.token_version).where(USERS.c.id == user.id)
            ).one()
            locked = state.locked_until is not None and state.locked_until > datetime.now(UTC)
            ok = bool(user.password_hash) and self.passwords.verify(user.password_hash, current)
            if locked or not ok:
                wrong = True
                if not locked:
                    self._register_failure(session, user.id)
                record_event(session, tenant_id=tenant_id, user_id=user.id,
                             action="auth.change_password_failed", entity="user",
                             entity_id=user.id, client=client)
            else:
                self.check_new_password(new, user.email)
                if self.passwords.verify(user.password_hash or "", new):
                    raise WeakPassword("New password must differ from the current one")
                user.password_hash = self.passwords.hash(new)
                new_version = state.token_version + 1  # invalidates all other access tokens
                session.execute(
                    update(USERS)
                    .where(USERS.c.id == user.id)
                    .values(
                        password_changed_at=datetime.now(UTC),
                        token_version=new_version,
                        must_change_password=False,
                        failed_login_count=0,
                        locked_until=None,
                    )
                )
                self.revoke_all_sessions(session, user.id, keep=session_id)
                record_event(session, tenant_id=tenant_id, user_id=user.id,
                             action="auth.password_changed", entity="user",
                             entity_id=user.id, client=client)
                session.flush()
                result = SessionTokens(
                    self._access_token(user, new_version, session_id),
                    self.tokens.ttl_seconds,
                    "",
                    user_dict(user, False),
                )
        if wrong or result is None:
            raise ApiError("Current password is incorrect", code="invalid_current_password")
        return result

    # ----- user management --------------------------------------------------------------------

    def list_users(self, tenant_id: uuid.UUID) -> list[dict[str, Any]]:
        with tenant_session(tenant_id, engine=self.engine) as session:
            rows = session.execute(
                select(User, USERS.c.must_change_password).order_by(User.created_at, User.email)
            ).all()
            return [user_dict(user, must_change) for user, must_change in rows]

    def create_user(
        self, actor_tenant: uuid.UUID, actor_id: uuid.UUID, actor_role: str, *, name: str,
        email: str, role: str, temporary_password: str, client: ClientInfo,
    ) -> dict[str, Any]:
        if role not in ROLES or not can_assign_role(actor_role, role):
            raise Forbidden("You cannot assign this role")
        self.check_new_password(temporary_password, email)
        try:
            with tenant_session(actor_tenant, engine=self.engine) as session:
                user = User(
                    tenant_id=actor_tenant, name=name.strip(), email=email.strip(), role=role,
                    password_hash=self.passwords.hash(temporary_password),
                )
                session.add(user)
                session.flush()
                session.execute(
                    update(USERS)
                    .where(USERS.c.id == user.id)
                    .values(must_change_password=True, password_changed_at=datetime.now(UTC))
                )
                record_event(session, tenant_id=actor_tenant, user_id=actor_id,
                             action="user.created", entity="user", entity_id=user.id,
                             after={"role": role, "email": user.email}, client=client.clean())
                return user_dict(user, True)
        except IntegrityError:
            raise Conflict("A user with this e-mail already exists", code="email_taken") from None

    def update_user(
        self, actor_tenant: uuid.UUID, actor_id: uuid.UUID, actor_role: str, target_id: uuid.UUID,
        *, role: str | None, is_active: bool | None, client: ClientInfo,
    ) -> dict[str, Any]:
        if role is None and is_active is None:
            raise ApiError("Nothing to change", code="nothing_to_change")
        if role is not None and (role not in ROLES or not can_assign_role(actor_role, role)):
            raise Forbidden("You cannot assign this role")
        with tenant_session(actor_tenant, engine=self.engine) as session:
            target = session.get(User, target_id)
            if target is None:
                raise NotFound()
            if ROLE_RANK.get(target.role, 99) > ROLE_RANK.get(actor_role, 0):
                raise Forbidden("You cannot change a user above your own role")
            owners = set(
                session.scalars(
                    select(User.id)
                    .where(User.role == "owner", User.is_active.is_(True))
                    .with_for_update()
                ).all()
            )
            new_role = role if role is not None else target.role
            new_active = is_active if is_active is not None else target.is_active
            if target.id in owners and (new_role != "owner" or not new_active) and len(owners) <= 1:
                raise Conflict(
                    "The last active owner cannot be demoted or disabled", code="last_owner"
                )
            before = {"role": target.role, "is_active": target.is_active}
            target.role = new_role
            target.is_active = new_active
            if before["is_active"] and not new_active:
                self.revoke_all_sessions(session, target.id)
            action = "user.role_changed" if new_role != before["role"] else "user.updated"
            if before["is_active"] != new_active:
                action = "user.disabled" if not new_active else "user.enabled"
            record_event(session, tenant_id=actor_tenant, user_id=actor_id, action=action,
                         entity="user", entity_id=target.id, before=before,
                         after={"role": new_role, "is_active": new_active}, client=client.clean())
            session.flush()
            return user_dict(target, self._auth_state(session, target.id)[1])

    def reset_password(
        self, actor_tenant: uuid.UUID, actor_id: uuid.UUID, target_id: uuid.UUID,
        temporary_password: str, client: ClientInfo,
    ) -> dict[str, Any]:
        with tenant_session(actor_tenant, engine=self.engine) as session:
            target = session.get(User, target_id)
            if target is None:
                raise NotFound()
            self.check_new_password(temporary_password, target.email)
            target.password_hash = self.passwords.hash(temporary_password)
            session.flush()
            session.execute(
                update(USERS)
                .where(USERS.c.id == target.id)
                .values(
                    password_changed_at=datetime.now(UTC),
                    must_change_password=True,
                    token_version=USERS.c.token_version + 1,
                    failed_login_count=0,
                    locked_until=None,
                )
            )
            self.revoke_all_sessions(session, target.id)
            record_event(session, tenant_id=actor_tenant, user_id=actor_id,
                         action="user.password_reset", entity="user", entity_id=target.id,
                         client=client.clean())
            return user_dict(target, True)

    # ----- API keys -----------------------------------------------------------------------------

    def list_api_keys(self, tenant_id: uuid.UUID) -> list[dict[str, Any]]:
        with tenant_session(tenant_id, engine=self.engine) as session:
            rows = session.execute(
                select(ApiKey, API_KEYS.c.expires_at).order_by(ApiKey.created_at.desc())
            ).all()
            return [api_key_dict(key, expires) for key, expires in rows]

    def create_api_key(
        self, tenant_id: uuid.UUID, actor_id: uuid.UUID, *, name: str, scopes: list[str],
        data_source_id: uuid.UUID | None, expires_at: datetime | None, client: ClientInfo,
    ) -> dict[str, Any]:
        unknown = [s for s in scopes if s not in API_KEY_SCOPES]
        if not scopes or unknown:
            raise ApiError(
                "Scopes must be a non-empty subset of: " + ", ".join(API_KEY_SCOPES),
                code="invalid_scopes",
            )
        if expires_at is not None and expires_at <= datetime.now(UTC):
            raise ApiError("Expiry must be in the future", code="invalid_expiry")
        for _ in range(5):  # the 8-character prefix is globally unique; retry on a collision
            full_key, prefix = generate_api_key()
            try:
                with tenant_session(tenant_id, engine=self.engine) as session:
                    source = session.get(DataSource, data_source_id) if data_source_id else None
                    if data_source_id is not None and source is None:
                        raise NotFound("Data source not found")
                    key = ApiKey(
                        tenant_id=tenant_id, label=name.strip(), key_prefix=prefix,
                        key_hash=hash_api_key(self.tokens.api_key_secret, full_key),
                        scopes=scopes, data_source_id=data_source_id,
                    )
                    session.add(key)
                    session.flush()
                    if expires_at is not None:  # P3 column: set with Core
                        session.execute(
                            update(API_KEYS)
                            .where(API_KEYS.c.id == key.id)
                            .values(expires_at=expires_at)
                        )
                    record_event(session, tenant_id=tenant_id, user_id=actor_id,
                                 action="apikey.created", entity="api_key", entity_id=key.id,
                                 after={"prefix": prefix, "scopes": scopes}, client=client.clean())
                    # The full key is returned here and never again.
                    return {**api_key_dict(key, expires_at), "key": full_key}
            except IntegrityError:
                continue
        raise Conflict("Could not allocate a key prefix, please retry", code="key_prefix_taken")

    def revoke_api_key(
        self, tenant_id: uuid.UUID, actor_id: uuid.UUID, key_id: uuid.UUID, client: ClientInfo
    ) -> None:
        with tenant_session(tenant_id, engine=self.engine) as session:
            key = session.get(ApiKey, key_id)
            if key is None:
                raise NotFound()
            if key.revoked_at is None:
                key.revoked_at = datetime.now(UTC)
                record_event(session, tenant_id=tenant_id, user_id=actor_id,
                             action="apikey.revoked", entity="api_key", entity_id=key.id,
                             after={"prefix": key.key_prefix}, client=client.clean())

    def authenticate_api_key(self, presented: str) -> ApiKeyPrincipal:
        secret = self.tokens.api_key_secret
        prefix = parse_api_key(presented)
        row = None
        if prefix is not None:
            with self.engine.connect() as connection:
                row = connection.execute(
                    text("SELECT * FROM auth_find_api_key(:prefix)"), {"prefix": prefix}
                ).mappings().first()
        if row is None:
            hash_api_key(secret, presented)  # same work as a real check: no timing difference
            raise InvalidToken()
        if not keys_match(row["key_hash"], secret, presented):
            raise InvalidToken()
        now = datetime.now(UTC)
        if (
            row["revoked_at"] is not None
            or (row["expires_at"] is not None and row["expires_at"] <= now)
            or row["tenant_status"] != "active"
        ):
            raise InvalidToken()
        with tenant_session(row["tenant_id"], engine=self.engine) as session:
            # At most one write per minute per key.
            session.execute(
                text(
                    "UPDATE api_keys SET last_used_at = now() WHERE id = :id AND "
                    "(last_used_at IS NULL OR last_used_at < now() - interval '1 minute')"
                ),
                {"id": row["key_id"]},
            )
        return ApiKeyPrincipal(
            key_id=row["key_id"],
            tenant_id=row["tenant_id"],
            label=row["label"],
            scopes=frozenset(row["scopes"]),
            data_source_id=row["data_source_id"],
        )

    # ----- first owner (command line) --------------------------------------------------

    def create_owner(
        self, *, workspace: str, email: str, name: str, password: str,
        create_workspace_name: str | None = None,
    ) -> uuid.UUID:
        """Create the first owner of a workspace. Refuses to overwrite an existing user."""
        self.check_new_password(password, email)
        with self.engine.connect() as connection:
            tenant_id = connection.execute(
                text("SELECT id FROM tenants WHERE slug = :slug"), {"slug": workspace}
            ).scalar_one_or_none()
        if tenant_id is None:
            if not create_workspace_name:
                raise NotFound("Workspace not found (use --create-workspace NAME to create it)")
            tenant_id = uuid.uuid4()
            with tenant_session(tenant_id, engine=self.engine) as session:
                session.add(Tenant(id=tenant_id, name=create_workspace_name, slug=workspace))
                session.flush()
                # every tenant has a company profile and settings (defaults) from the start
                session.execute(
                    insert(TenantProfile).values(
                        tenant_id=tenant_id, legal_name=create_workspace_name,
                        display_name=create_workspace_name,
                    )
                )  # fmt: skip
                session.execute(insert(TenantSettings).values(tenant_id=tenant_id))
        try:
            with tenant_session(tenant_id, engine=self.engine) as session:
                user = User(
                    tenant_id=tenant_id, name=name, email=email.strip(), role="owner",
                    password_hash=self.passwords.hash(password),
                )
                session.add(user)
                session.flush()
                session.execute(
                    update(USERS)
                    .where(USERS.c.id == user.id)
                    .values(password_changed_at=datetime.now(UTC))
                )
                record_event(session, tenant_id=tenant_id, user_id=user.id,
                             action="user.owner_created", entity="user", entity_id=user.id,
                             after={"role": "owner", "email": user.email})
                return user.id
        except IntegrityError:
            raise Conflict("A user with this e-mail already exists", code="email_taken") from None
