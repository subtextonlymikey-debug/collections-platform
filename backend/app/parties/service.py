"""Database operations behind the party endpoints. Call every function with a session that is
already scoped to ONE tenant (``tenant_session``): row level security hides every other tenant's
rows, so a foreign id simply finds nothing (``ResourceNotFound``, answered 404, never 403).

Every function that changes something writes its security event in the SAME transaction, and
only when something really changed (no event for a no-op). Events never hold a name, phone,
e-mail, GSTIN or note: personal fields appear as ``[personal]``. Nothing here logs.

Database errors carry parameter values (personal data). ``transact`` is the one place that
catches them, and it re-raises a fixed, unchained error.

Consent has ONE code path: ``record_opt_in`` (all the rules live in ``consent.check_opt_in``) and
``record_opt_out``. Nothing else in the code base may write ``whatsapp_opt_in`` (a test checks).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypeVar

from sqlalchemy import and_, exists, func, insert, not_, or_, select, text, tuple_, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DataError, IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.errors import ApiError
from app.auth.service import ClientInfo, record_event
from app.db import tenant_session
from app.models import CreditNote, DataSource, Invoice, Party, Payment
from app.parties import consent, schemas
from app.parties.consent import ConsentFacts
from app.parties.duplicates import REASONS, DuplicateGroup, PartyKeys, group_duplicates
from app.parties.errors import (
    Busy,
    DatabaseRejected,
    HasOpenInvoices,
    ManagedBySource,
    MergedParty,
    NotDeleted,
    PartyDeleted,
    PhoneRequired,
    StorageError,
)
from app.parties.merge import PartyFacts, plan_merge
from app.parties.query import PartyQuery, PartyQueryError, encode_cursor, prefix_upper_bound
from app.tenants.service import ResourceNotFound, StaleVersion
from app.tenants.validation import ValidationFailure

P = Party.__table__
DS = DataSource.__table__
INVOICES = Invoice.__table__
PAYMENTS = Payment.__table__
CREDIT_NOTES = CreditNote.__table__

OPEN_INVOICE_STATUSES = ("open", "partial", "disputed")
PERSONAL_FIELDS = frozenset({"name", "phone", "email", "gstin", "notes"})
PERSONAL_MARK = "[personal]"
MANUAL_SOURCE_NAME = "Manual entry"
_BUSY_STATES = frozenset({"40P01", "55P03", "57014", "40001"})  # deadlock, lock, timeout, serial.

T = TypeVar("T")

_COLUMNS = (
    P.c.id, P.c.data_source_id, P.c.source_id, P.c.name, P.c.name_lower, P.c.phone_e164,
    P.c.email, P.c.gstin, P.c.credit_days, P.c.language, P.c.whatsapp_opt_in,
    P.c.opt_in_source, P.c.opt_in_at, P.c.opt_in_phone, P.c.do_not_remind, P.c.notes, P.c.tags,
    P.c.deleted_at, P.c.merged_into_id, P.c.missing_since, P.c.version, P.c.created_at,
    P.c.updated_at, DS.c.kind.label("source_kind"),
)  # fmt: skip


@dataclass(frozen=True)
class Actor:
    """Who is acting. ``user_id`` is None for a customer's own message (a STOP reply, P17)."""

    user_id: uuid.UUID | None = None
    client: ClientInfo | None = None


@dataclass(frozen=True)
class MergeResult:
    survivor: Any
    merged_ids: tuple[uuid.UUID, ...]
    moved: dict[str, int]


# --- the one place database errors are caught ---------------------------------------------------


def _failure_for(error: SQLAlchemyError) -> ApiError:
    sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
    if isinstance(error, IntegrityError | DataError):
        return DatabaseRejected()
    if sqlstate in _BUSY_STATES:
        return Busy()
    return StorageError()


def transact(engine: Engine | None, tenant_id: uuid.UUID, work: Callable[[Session], T]) -> T:
    """Run ``work`` in one tenant transaction (commit included). A database error becomes a
    fixed error with no SQL, no parameters and no chained cause."""
    failure: ApiError | None = None
    try:
        with tenant_session(tenant_id, engine=engine) as session:
            return work(session)
    except SQLAlchemyError as error:
        failure = _failure_for(error)
    raise failure


# --- reading ------------------------------------------------------------------------------------


def _base():
    joined = P.join(DS, and_(DS.c.tenant_id == P.c.tenant_id, DS.c.id == P.c.data_source_id))
    return select(*_COLUMNS).select_from(joined)


def is_managed(row: Any) -> bool:
    """Imported from an external source: its source-owned fields belong to that source."""
    return row.source_id is not None and row.source_kind != "manual"


def facts_of(row: Any) -> ConsentFacts:
    return ConsentFacts(
        deleted=row.deleted_at is not None,
        phone=row.phone_e164,
        whatsapp_opt_in=row.whatsapp_opt_in,
        opt_in_phone=row.opt_in_phone,
        do_not_remind=row.do_not_remind,
    )


def _iso(moment: datetime | None) -> str | None:
    return None if moment is None else moment.astimezone(UTC).isoformat()


def party_view(row: Any) -> dict[str, Any]:
    """What the API returns. Never ``source_hash``; never the consent phone."""
    decision = consent.can_message(facts_of(row))
    return {
        "id": str(row.id),
        "name": row.name,
        "phone": row.phone_e164,
        "email": row.email,
        "gstin": row.gstin,
        "credit_days": row.credit_days,
        "language": row.language,
        "notes": row.notes,
        "tags": list(row.tags),
        "do_not_remind": row.do_not_remind,
        "whatsapp_opt_in": row.whatsapp_opt_in,
        "opt_in_source": row.opt_in_source,
        "opt_in_at": _iso(row.opt_in_at),
        "can_message": decision.allowed,
        "can_message_reason": None if decision.reason is None else decision.reason.value,
        "managed_by_source": is_managed(row),
        "missing_from_source": row.missing_since is not None,
        "data_source_id": str(row.data_source_id),
        "source_id": row.source_id,
        "deleted_at": _iso(row.deleted_at),
        "merged_into_id": None if row.merged_into_id is None else str(row.merged_into_id),
        "version": row.version,
        "etag": f'"{row.version}"',
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _load(
    session: Session,
    tenant_id: uuid.UUID,
    party_id: uuid.UUID,
    *,
    can_see_deleted: bool,
    lock: str | None = None,
) -> Any:
    """The party, or ResourceNotFound (missing, another tenant's, or deleted and not visible to
    this caller). ``lock`` is None, "edit" (FOR NO KEY UPDATE) or "full" (FOR UPDATE: also keeps
    new invoices for this party from being inserted until we commit)."""
    if lock is not None:
        statement = select(P.c.id).where(P.c.tenant_id == tenant_id, P.c.id == party_id)
        session.execute(statement.with_for_update(key_share=lock == "edit"))
    row = session.execute(
        _base().where(P.c.tenant_id == tenant_id, P.c.id == party_id)
    ).one_or_none()
    if row is None or (row.deleted_at is not None and not can_see_deleted):
        raise ResourceNotFound("party")
    return row


def get_party(
    session: Session, tenant_id: uuid.UUID, party_id: uuid.UUID, *, can_see_deleted: bool
) -> Any:
    return _load(session, tenant_id, party_id, can_see_deleted=can_see_deleted)


def can_message_clause():
    """The consent rule as SQL (a test proves it equals ``consent.can_message``)."""
    return and_(
        P.c.deleted_at.is_(None),
        P.c.phone_e164.is_not(None),
        P.c.whatsapp_opt_in.is_(True),
        P.c.opt_in_phone.is_not(None),
        P.c.opt_in_phone == P.c.phone_e164,
        P.c.do_not_remind.is_(False),
    )


def build_list_statement(tenant_id: uuid.UUID, query: PartyQuery, after: Any = None):
    """The SELECT behind GET /parties (separate so the query plan can be tested). ``after`` is
    the (name_lower, id) position of the cursor row."""
    statement = _base().where(P.c.tenant_id == tenant_id)
    if not query.include_deleted:
        statement = statement.where(P.c.deleted_at.is_(None))
    if query.prefix is not None:
        # Range on the text_pattern_ops index: no LIKE, so no wildcard can be injected.
        statement = statement.where(P.c.name_lower.op("~>=~", is_comparison=True)(query.prefix))
        bound = prefix_upper_bound(query.prefix)
        if bound is not None:
            statement = statement.where(P.c.name_lower.op("~<~", is_comparison=True)(bound))
    if query.phone is not None:
        statement = statement.where(P.c.phone_e164 == query.phone)
    if query.gstin is not None:
        statement = statement.where(P.c.gstin == query.gstin)
    if query.language is not None:
        statement = statement.where(P.c.language == query.language)
    if query.do_not_remind is not None:
        statement = statement.where(P.c.do_not_remind.is_(query.do_not_remind))
    if query.tag is not None:
        statement = statement.where(P.c.tags.any(query.tag))
    if query.can_message is True:
        statement = statement.where(can_message_clause())
    elif query.can_message is False:
        statement = statement.where(not_(can_message_clause()))
    if after is not None:
        statement = statement.where(
            tuple_(P.c.name_lower, P.c.id) > tuple_(after.name_lower, after.id)
        )
    return statement.order_by(P.c.name_lower, P.c.id).limit(query.limit + 1)


def list_parties(
    session: Session, tenant_id: uuid.UUID, query: PartyQuery
) -> tuple[list[Any], str | None]:
    """One page, ordered by (name_lower, id), and the cursor of the next page (None at the end).
    Keyset pagination: rows inserted meanwhile never cause a duplicate or a gap behind the
    cursor. (A row RENAMED between two pages can be seen twice or missed: its position moved.)"""
    after = None
    if query.cursor is not None:
        after = session.execute(
            select(P.c.name_lower, P.c.id).where(
                P.c.tenant_id == tenant_id, P.c.id == query.cursor
            )
        ).one_or_none()
        if after is None:
            raise PartyQueryError("cursor", "is not valid")
    rows = session.execute(build_list_statement(tenant_id, query, after)).all()
    page = rows[: query.limit]
    has_more = len(rows) > query.limit and bool(page)
    return page, (encode_cursor(page[-1].id) if has_more else None)


# --- events -------------------------------------------------------------------------------------


def audit_fields(values: Mapping[str, object]) -> dict[str, object]:
    """Column values -> API names, with every personal value replaced by a fixed mark."""
    shown: dict[str, object] = {}
    for column, value in values.items():
        api = schemas.API_NAME.get(column, column)
        shown[api] = PERSONAL_MARK if api in PERSONAL_FIELDS else value
    return shown


def _event(
    session: Session,
    tenant_id: uuid.UUID,
    actor: Actor,
    action: str,
    party_id: uuid.UUID,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> None:
    record_event(
        session, tenant_id=tenant_id, user_id=actor.user_id, action=action, entity="party",
        entity_id=party_id, before=before, after=after, client=actor.client,
    )  # fmt: skip


def _set(session: Session, tenant_id: uuid.UUID, party_id: uuid.UUID, **values: Any) -> None:
    session.execute(
        update(P)
        .where(P.c.tenant_id == tenant_id, P.c.id == party_id)
        .values(**values)
    )


# --- create / edit ------------------------------------------------------------------------------


def _manual_source(session: Session, tenant_id: uuid.UUID) -> uuid.UUID:
    """The tenant's manual data source: found, or created once. Two requests that arrive
    together queue on an advisory lock, so only one creates it. (A tenant that already has
    several manual sources keeps using the oldest.)"""
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"parties:manual-source:{tenant_id}"},
    )
    found = session.execute(
        select(DS.c.id)
        .where(DS.c.tenant_id == tenant_id, DS.c.kind == "manual")
        .order_by(DS.c.created_at, DS.c.id)
        .limit(1)
    ).scalar_one_or_none()
    if found is not None:
        return found
    return session.execute(
        insert(DS)
        .values(tenant_id=tenant_id, kind="manual", name=MANUAL_SOURCE_NAME)
        .returning(DS.c.id)
    ).scalar_one()


def create_party(
    session: Session, tenant_id: uuid.UUID, values: Mapping[str, object], actor: Actor
) -> Any:
    """``values`` comes from ``schemas.parse_create``. Opt-in can never be set here."""
    source_id = _manual_source(session, tenant_id)
    party_id = uuid.uuid4()
    session.execute(
        insert(P).values(id=party_id, tenant_id=tenant_id, data_source_id=source_id, **values)
    )
    _event(session, tenant_id, actor, "party.created", party_id, None, audit_fields(values))
    return _load(session, tenant_id, party_id, can_see_deleted=True)


def update_party(
    session: Session,
    tenant_id: uuid.UUID,
    party_id: uuid.UUID,
    *,
    expected_version: int,
    values: Mapping[str, object],
    actor: Actor,
    can_see_deleted: bool,
) -> tuple[Any, bool]:
    """PATCH. Returns (party, changed). Order of refusals: not found, deleted, stale version,
    source-owned field of an imported party. A value equal to the current one is not an edit."""
    row = _load(session, tenant_id, party_id, can_see_deleted=can_see_deleted, lock="edit")
    if row.deleted_at is not None:
        raise PartyDeleted()
    if row.version != expected_version:
        raise StaleVersion(row.version)
    changes = {column: value for column, value in values.items() if getattr(row, column) != value}
    if is_managed(row) and changes.keys() & schemas.SOURCE_OWNED_COLUMNS:
        raise ManagedBySource()
    if not changes:
        return row, False
    updated = session.execute(
        update(P)
        .where(P.c.tenant_id == tenant_id, P.c.id == party_id, P.c.version == expected_version)
        .values(**changes)
        .returning(P.c.id)
    ).first()
    if updated is None:  # cannot happen while we hold the lock; the database is the final judge
        current = session.execute(select(P.c.version).where(P.c.id == party_id)).scalar_one()
        raise StaleVersion(current)
    before = audit_fields({column: getattr(row, column) for column in changes})
    _event(session, tenant_id, actor, "party.updated", party_id, before, audit_fields(changes))
    return _load(session, tenant_id, party_id, can_see_deleted=True), True


# --- delete / restore ---------------------------------------------------------------------------


def delete_party(
    session: Session,
    tenant_id: uuid.UUID,
    party_id: uuid.UUID,
    actor: Actor,
    *,
    can_see_deleted: bool,
) -> Any:
    """Soft delete. Refused while the party has open, partly paid or disputed invoices."""
    row = _load(session, tenant_id, party_id, can_see_deleted=can_see_deleted, lock="full")
    if row.deleted_at is not None:
        raise PartyDeleted()
    has_open = session.execute(
        select(
            exists().where(
                INVOICES.c.tenant_id == tenant_id,
                INVOICES.c.party_id == party_id,
                INVOICES.c.deleted_at.is_(None),
                INVOICES.c.status.in_(OPEN_INVOICE_STATUSES),
            )
        )
    ).scalar_one()
    if has_open:
        raise HasOpenInvoices()
    _set(session, tenant_id, party_id, deleted_at=func.now())
    _event(session, tenant_id, actor, "party.deleted", party_id, {"deleted": False},
           {"deleted": True})  # fmt: skip
    return _load(session, tenant_id, party_id, can_see_deleted=True)


def restore_party(
    session: Session,
    tenant_id: uuid.UUID,
    party_id: uuid.UUID,
    actor: Actor,
    *,
    can_see_deleted: bool,
) -> Any:
    """Clears ``deleted_at`` (an import never does). A merged party stays merged."""
    row = _load(session, tenant_id, party_id, can_see_deleted=can_see_deleted, lock="edit")
    if row.deleted_at is None:
        raise NotDeleted()
    if row.merged_into_id is not None:
        raise MergedParty()
    _set(session, tenant_id, party_id, deleted_at=None)
    _event(session, tenant_id, actor, "party.restored", party_id, {"deleted": True},
           {"deleted": False})  # fmt: skip
    return _load(session, tenant_id, party_id, can_see_deleted=True)


# --- consent: the only code that writes whatsapp_opt_in ------------------------------------------


def record_opt_in(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    party_id: uuid.UUID,
    source: object,
    at: object,
    actor: Actor,
    can_see_deleted: bool = False,
    now: datetime | None = None,
) -> tuple[Any, bool]:
    """Record a consent: a source from the fixed list, a moment that is not in the future, the
    acting user, and the phone number the party has RIGHT NOW (stored as ``opt_in_phone``: if
    the number changes later, the consent no longer counts). Returns (party, changed)."""
    opt_in = consent.check_opt_in(source, at, datetime.now(UTC) if now is None else now)
    row = _load(session, tenant_id, party_id, can_see_deleted=can_see_deleted, lock="edit")
    if row.deleted_at is not None:
        raise PartyDeleted()
    if row.phone_e164 is None:
        raise PhoneRequired()
    current = (row.whatsapp_opt_in, row.opt_in_source, row.opt_in_at, row.opt_in_phone)
    if current == (True, opt_in.source, opt_in.at, row.phone_e164):
        return row, False
    _set(
        session, tenant_id, party_id, whatsapp_opt_in=True, opt_in_source=opt_in.source,
        opt_in_at=opt_in.at, opt_in_phone=row.phone_e164,
    )  # fmt: skip
    before = {"whatsapp_opt_in": row.whatsapp_opt_in, "opt_in_source": row.opt_in_source,
              "opt_in_at": _iso(row.opt_in_at)}  # fmt: skip
    after = {"whatsapp_opt_in": True, "opt_in_source": opt_in.source,
             "opt_in_at": _iso(opt_in.at), "opt_in_phone": PERSONAL_MARK}  # fmt: skip
    _event(session, tenant_id, actor, "party.opt_in", party_id, before, after)
    return _load(session, tenant_id, party_id, can_see_deleted=True), True


def record_opt_out(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    party_id: uuid.UUID,
    actor: Actor,
    can_see_deleted: bool = False,
) -> tuple[Any, bool]:
    """Revoke consent. Always allowed (also for a deleted party). The evidence is cleared from
    the row and stays in the audit log. P17 calls this for a STOP reply (``Actor()``).
    Returns (party, changed); a party that has not opted in is a no-op."""
    row = _load(session, tenant_id, party_id, can_see_deleted=can_see_deleted, lock="edit")
    if not row.whatsapp_opt_in:
        return row, False
    _set(
        session, tenant_id, party_id, whatsapp_opt_in=False, opt_in_source=None,
        opt_in_at=None, opt_in_phone=None,
    )  # fmt: skip
    before = {"whatsapp_opt_in": True, "opt_in_source": row.opt_in_source,
              "opt_in_at": _iso(row.opt_in_at)}  # fmt: skip
    _event(session, tenant_id, actor, "party.opt_out", party_id, before,
           {"whatsapp_opt_in": False})  # fmt: skip
    return _load(session, tenant_id, party_id, can_see_deleted=True), True


# --- duplicates and merge -----------------------------------------------------------------------


def find_duplicates(
    session: Session, tenant_id: uuid.UUID, reason: str | None = None
) -> list[DuplicateGroup]:
    """Live parties of this tenant that share a phone, a GSTIN or a lower-case name."""
    live = [P.c.tenant_id == tenant_id, P.c.deleted_at.is_(None)]

    def repeated(column):
        return (
            select(column).where(*live, column.is_not(None)).group_by(column)
            .having(func.count() > 1)
        )  # fmt: skip

    wanted = {"phone": P.c.phone_e164, "gstin": P.c.gstin, "name": P.c.name_lower}
    columns = [wanted[reason]] if reason is not None else list(wanted.values())
    rows = session.execute(
        select(P.c.id, P.c.name_lower, P.c.phone_e164, P.c.gstin)
        .where(*live)
        .where(or_(*[column.in_(repeated(column)) for column in columns]))
    ).all()
    keys = [PartyKeys(r.id, r.name_lower, r.phone_e164, r.gstin) for r in rows]
    return group_duplicates(keys, [reason] if reason is not None else REASONS)


def merge_parties(
    session: Session,
    tenant_id: uuid.UUID,
    survivor_id: uuid.UUID,
    merge_ids: Sequence[uuid.UUID],
    actor: Actor,
) -> MergeResult:
    """One transaction: lock every row in id order (two merges can never deadlock each other),
    move the invoices, payments and credit notes to the survivor, point each merged party at the
    survivor and soft-delete it, and apply the planner's changes to the survivor. A party of
    another tenant is invisible, so it counts as not found and NOTHING changes."""
    if survivor_id in merge_ids or len(set(merge_ids)) != len(merge_ids):
        raise ValidationFailure("merge_ids", "must not repeat an id or contain the survivor")
    ids = sorted({survivor_id, *merge_ids})
    locked = (
        session.execute(
            select(P.c.id)
            .where(P.c.tenant_id == tenant_id, P.c.id.in_(ids))
            .order_by(P.c.id)
            .with_for_update()
        )
        .scalars()
        .all()
    )
    if len(locked) != len(ids):
        raise ResourceNotFound("party")
    rows = {
        row.id: row
        for row in session.execute(
            select(P.c.id, P.c.deleted_at, P.c.do_not_remind, P.c.tags, P.c.notes).where(
                P.c.tenant_id == tenant_id, P.c.id.in_(ids)
            )
        )
    }
    if any(row.deleted_at is not None for row in rows.values()):
        raise PartyDeleted()

    def facts(party_id: uuid.UUID) -> PartyFacts:
        row = rows[party_id]
        return PartyFacts(row.id, row.do_not_remind, tuple(row.tags), row.notes)

    plan = plan_merge(facts(survivor_id), [facts(party_id) for party_id in merge_ids])

    moved: dict[str, int] = {}
    for name, table in (
        ("invoices", INVOICES), ("payments", PAYMENTS), ("credit_notes", CREDIT_NOTES),
    ):  # fmt: skip
        result = session.execute(
            update(table)
            .where(table.c.tenant_id == tenant_id, table.c.party_id.in_(plan.merged_ids))
            .values(party_id=survivor_id)
            .returning(table.c.id)
        )
        moved[name] = len(result.all())

    # Parties merged earlier into one of these now point at the survivor: never a chain, so the
    # importer resolves a merged source id in one step.
    session.execute(
        update(P)
        .where(P.c.tenant_id == tenant_id, P.c.merged_into_id.in_(plan.merged_ids))
        .values(merged_into_id=survivor_id)
    )
    session.execute(
        update(P)
        .where(P.c.tenant_id == tenant_id, P.c.id.in_(plan.merged_ids))
        .values(merged_into_id=survivor_id, deleted_at=func.now())
    )
    if plan.changes:
        _set(session, tenant_id, survivor_id, **plan.changes)

    after = {
        "survivor_id": str(survivor_id),
        "merged_ids": [str(party_id) for party_id in plan.merged_ids],
        "moved": moved,
        "survivor_fields_changed": sorted(schemas.API_NAME.get(c, c) for c in plan.changes),
    }
    _event(session, tenant_id, actor, "party.merged", survivor_id, None, after)
    survivor = _load(session, tenant_id, survivor_id, can_see_deleted=True)
    return MergeResult(survivor, plan.merged_ids, moved)
