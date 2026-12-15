"""ingest_batch: the one function that writes source-owned data.

One ingest at a time per data source (advisory lock), on ONE database connection. Each chunk is
its own transaction. Database exceptions carry parameter values (personal data), so they are
never logged, chained or re-raised from here.
"""

import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field

from sqlalchemy import case, func, literal_column, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from app.auth.service import record_event
from app.db import get_engine, tenant_session
from app.ingest import normalize as n
from app.ingest.checks import P4_CHECKS
from app.ingest.errors import Code, IngestError
from app.ingest.hashing import content_hash
from app.ingest.present import present_ids
from app.ingest.raw import prepare_raw
from app.ingest.schema import (
    Allocation,
    CreditNote,
    Invoice,
    Party,
    Payment,
    parse_record,
    warnings_for,
)
from app.models import CreditNote as CreditNoteRow
from app.models import DataSource, PaymentAllocation, SyncRun
from app.models import Invoice as InvoiceRow
from app.models import Party as PartyRow
from app.models import Payment as PaymentRow

MAX_BATCH = 5000
CHUNK = 500
MAX_SUMMARY = 20
ORDER = (Party, Invoice, Payment, CreditNote, Allocation)
TABLES = {
    Party: PartyRow.__table__,
    Invoice: InvoiceRow.__table__,
    Payment: PaymentRow.__table__,
    CreditNote: CreditNoteRow.__table__,
}


class IngestFailed(RuntimeError):
    """The batch could not be processed. The message never contains input or SQL."""


class BatchTooLarge(IngestFailed):
    pass


class UnknownDataSource(IngestFailed):
    pass


@dataclass
class IngestResult:
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    rejected: int = 0
    missing_flagged: int = 0
    missing_cleared: int = 0
    snapshot_skipped: bool = False
    warnings: list[dict] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)

    def reject(self, row: int, source_id: str | None, code: Code) -> None:
        self.rejected += 1
        self.errors.append({"row": row, "source_id": source_id, "code": code.value})

    def warn(self, row: int, source_id: str, code: str) -> None:
        self.warnings.append({"row": row, "source_id": source_id, "code": code})


@dataclass
class _Context:
    tenant_id: uuid.UUID
    data_source_id: uuid.UUID
    payment_source: str
    connection: Connection
    result: IngestResult

    def session(self):
        return tenant_session(self.tenant_id, engine=self.connection)


def _safe_source_id(item: object) -> str | None:
    try:
        return n.source_id(item.get("source_id")) if isinstance(item, dict) else None
    except IngestError:
        return None


def _validate(batch: Sequence[object], result: IngestResult) -> dict[type, list]:
    grouped: dict[type, list] = {kind: [] for kind in ORDER}
    seen: set[tuple[type, str]] = set()
    for row, item in enumerate(batch):
        if isinstance(item, IngestError):  # an unreadable line
            result.reject(row, None, item.code)
            continue
        try:
            record = parse_record(item, P4_CHECKS)
        except IngestError as error:
            result.reject(row, _safe_source_id(item), error.code)
            continue
        key = (type(record), record.source_id)
        if key in seen:
            result.reject(row, record.source_id, Code.DUPLICATE_SOURCE_ID)
            continue
        seen.add(key)
        grouped[type(record)].append((row, record))
    for rows in grouped.values():
        rows.sort(key=lambda pair: pair[1].source_id)  # D9
    return grouped


def _ids(session, ctx: _Context, model, source_ids: set[str]) -> dict[str, uuid.UUID]:
    if not source_ids:
        return {}
    target = model.id
    if model is PartyRow:
        # P7: a party that was merged into another resolves to the survivor, so the source
        # system's old id keeps landing on the right customer. A merge never leaves a chain
        # (it repoints earlier merges), so one step is enough.
        target = func.coalesce(PartyRow.merged_into_id, PartyRow.id)
    query = select(model.source_id, target).where(
        model.data_source_id == ctx.data_source_id, model.source_id.in_(source_ids)
    )
    return dict(session.execute(query).all())


def _values(ctx: _Context, record, refs: dict) -> dict | Code:
    """Column values for one record, or the code of the reference that does not exist."""
    values = {
        "id": uuid.uuid4(),
        "tenant_id": ctx.tenant_id,
        "data_source_id": ctx.data_source_id,
        "source_id": record.source_id,
        "source_hash": content_hash(record),
        "last_synced_at": func.now(),
    }
    if isinstance(record, Party):
        values |= {
            "name": record.name,
            "phone_e164": record.phone,
            "email": record.email,
            "gstin": record.gstin,
            "credit_days": record.credit_days or 0,
        }
        return values
    party_id = refs["party"].get(record.party_source_id)
    if party_id is None:
        return Code.UNKNOWN_PARTY
    values["party_id"] = party_id
    if isinstance(record, Invoice):
        for name in (
            "invoice_number",
            "invoice_date",
            "due_date",
            "original_amount",
            "pending_amount",
            "currency",
            "status",
        ):
            values[name] = getattr(record, name)
    elif isinstance(record, Payment):
        values["source"] = ctx.payment_source
        for name in ("amount", "method", "received_at", "external_id", "reference"):
            values[name] = getattr(record, name)
    else:
        invoice_id = None
        if record.invoice_source_id is not None:
            invoice_id = refs["invoice"].get(record.invoice_source_id)
            if invoice_id is None:
                return Code.UNKNOWN_INVOICE
        values |= {
            "invoice_id": invoice_id,
            "number": record.number,
            "amount": record.amount,
            "issued_on": record.issued_on,
            "reason": record.reason,
        }
    return values


def _upsert(table, rows: list[dict]):
    statement = pg_insert(table).values(rows)
    keep = {"id", "tenant_id", "data_source_id", "source_id"}
    changes = {name: statement.excluded[name] for name in rows[0] if name not in keep}
    condition = table.c.source_hash.is_distinct_from(statement.excluded.source_hash)
    if "deleted_at" in table.c:
        condition &= table.c.deleted_at.is_(None)  # D7
    if table.name == "invoices":  # D2
        changes["status"] = case(
            (
                (table.c.status == "disputed")
                & statement.excluded.status.in_(("open", "partial")),
                table.c.status,
            ),
            else_=statement.excluded.status,
        )
    return statement.on_conflict_do_update(
        index_elements=["tenant_id", "data_source_id", "source_id"],
        index_where=table.c.source_id.is_not(None),
        set_=changes,
        where=condition,
    ).returning(table.c.source_id, literal_column("(xmax = 0)").label("inserted"))


def _write_records(ctx: _Context, kind: type, chunk: list) -> IngestResult:
    """One transaction. The returned tally counts only if this function returns."""
    tally = IngestResult()
    table = TABLES[kind]
    records = [record for _, record in chunk]
    with ctx.session() as session:
        refs = {"party": {}, "invoice": {}}
        if kind is not Party:
            refs["party"] = _ids(session, ctx, PartyRow, {r.party_source_id for r in records})
        if kind is CreditNote:
            wanted = {r.invoice_source_id for r in records if r.invoice_source_id}
            refs["invoice"] = _ids(session, ctx, InvoiceRow, wanted)

        columns = [table.c.source_id]
        columns += [table.c[c] for c in ("deleted_at", "status") if c in table.c]
        existing = {
            row.source_id: row
            for row in session.execute(
                select(*columns).where(
                    table.c.data_source_id == ctx.data_source_id,
                    table.c.source_id.in_([r.source_id for r in records]),
                )
            )
        }

        ready, to_write = [], []
        for row, record in chunk:
            values = _values(ctx, record, refs)
            if isinstance(values, Code):
                tally.reject(row, record.source_id, values)
            else:
                ready.append((row, record))
                to_write.append(values)
        written = {}
        if to_write:
            written = dict(session.execute(_upsert(table, to_write)).all())

        for row, record in ready:
            old = existing.get(record.source_id)
            for code in warnings_for(record):
                tally.warn(row, record.source_id, code)
            if record.source_id not in written:
                tally.unchanged += 1
                if old is not None and getattr(old, "deleted_at", None) is not None:
                    tally.warn(row, record.source_id, "soft_deleted")
                continue
            if written[record.source_id]:
                tally.created += 1
            else:
                tally.updated += 1
            if (
                kind is Invoice
                and old is not None
                and old.status == "disputed"
                and record.status in ("paid", "cancelled", "written_off")
            ):
                tally.warn(row, record.source_id, "dispute_overridden_by_source")
    return tally


def _write_allocations(ctx: _Context, _kind: type, chunk: list) -> IngestResult:
    """payment_allocations has no source columns: the key is (payment, invoice)."""
    tally = IngestResult()
    table = PaymentAllocation.__table__
    with ctx.session() as session:
        payments = _ids(session, ctx, PaymentRow, {r.payment_source_id for _, r in chunk})
        invoices = _ids(session, ctx, InvoiceRow, {r.invoice_source_id for _, r in chunk})
        for row, record in chunk:
            payment_id = payments.get(record.payment_source_id)
            invoice_id = invoices.get(record.invoice_source_id)
            if payment_id is None or invoice_id is None:
                code = Code.UNKNOWN_PAYMENT if payment_id is None else Code.UNKNOWN_INVOICE
                tally.reject(row, record.source_id, code)
                continue
            # Same lock as app.ledger_guard, so manual allocations wait for us and we for them.
            cap = session.execute(
                select(PaymentRow.amount)
                .where(PaymentRow.id == payment_id)
                .with_for_update(key_share=True)
            ).scalar_one()
            others = session.execute(
                select(func.coalesce(func.sum(table.c.amount), 0)).where(
                    table.c.payment_id == payment_id, table.c.invoice_id != invoice_id
                )
            ).scalar_one()
            if others + record.amount > cap:
                tally.reject(row, record.source_id, Code.ALLOCATION_EXCEEDS_PAYMENT)
                continue
            statement = pg_insert(table).values(
                id=uuid.uuid4(),
                tenant_id=ctx.tenant_id,
                payment_id=payment_id,
                invoice_id=invoice_id,
                amount=record.amount,
            )
            statement = statement.on_conflict_do_update(
                index_elements=["tenant_id", "payment_id", "invoice_id"],
                set_={"amount": statement.excluded.amount},
                where=table.c.amount != statement.excluded.amount,
            ).returning(literal_column("(xmax = 0)"))
            inserted = session.execute(statement).scalar_one_or_none()
            if inserted is None:
                tally.unchanged += 1
            elif inserted:
                tally.created += 1
            else:
                tally.updated += 1
    return tally


def _merge(total: IngestResult, part: IngestResult) -> None:
    for name in ("created", "updated", "unchanged", "rejected"):
        setattr(total, name, getattr(total, name) + getattr(part, name))
    total.warnings += part.warnings
    total.errors += part.errors


def _database_code(error: SQLAlchemyError) -> Code:
    diag = getattr(getattr(error, "orig", None), "diag", None)
    if getattr(diag, "constraint_name", None) == "uq_payments_external":
        return Code.DUPLICATE_EXTERNAL_ID
    return Code.DATABASE_REJECTED


def _write_chunk(ctx: _Context, kind: type, chunk: list) -> None:
    write = _write_allocations if kind is Allocation else _write_records
    try:
        _merge(ctx.result, write(ctx, kind, chunk))
        return
    except SQLAlchemyError as error:
        if isinstance(error, DBAPIError) and error.connection_invalidated:
            raise
    for row, record in chunk:  # isolate the bad record
        try:
            _merge(ctx.result, write(ctx, kind, [(row, record)]))
        except SQLAlchemyError as error:
            if isinstance(error, DBAPIError) and error.connection_invalidated:
                raise
            ctx.result.reject(row, record.source_id, _database_code(error))


def _mark_missing(ctx: _Context, batch: Sequence[object], snapshot: bool) -> None:
    """D6: only ``missing_since`` changes. Nothing is deleted, closed or zeroed."""
    present, complete = present_ids(batch)
    flag = snapshot and complete
    ctx.result.snapshot_skipped = snapshot and not complete
    kinds = {"party": Party, "invoice": Invoice, "payment": Payment, "credit_note": CreditNote}
    with ctx.session() as session:
        for name, kind in kinds.items():
            table = TABLES[kind]
            scope = [table.c.data_source_id == ctx.data_source_id, table.c.source_id.is_not(None)]
            if "deleted_at" in table.c:
                scope.append(table.c.deleted_at.is_(None))
            returned = update(table).where(
                *scope, table.c.source_id.in_(present[name]), table.c.missing_since.is_not(None)
            )
            cleared = session.execute(
                returned.values(missing_since=None).returning(table.c.id)
            ).all()
            ctx.result.missing_cleared += len(cleared)
            if flag:
                gone = update(table).where(
                    *scope,
                    table.c.source_id.not_in(present[name]),
                    table.c.missing_since.is_(None),
                )
                flagged = session.execute(
                    gone.values(missing_since=func.now()).returning(table.c.id)
                ).all()
                ctx.result.missing_flagged += len(flagged)


def _start(
    ctx: _Context, received: int, batch_id: str | None, snapshot: bool, raw_payload: object
) -> tuple[uuid.UUID | None, dict]:
    """(run id, {}) for a new run, or (None, stored result) for a replayed batch_id."""
    with ctx.session() as session:
        if batch_id is not None:
            stored = session.execute(
                select(SyncRun.result).where(
                    SyncRun.data_source_id == ctx.data_source_id, SyncRun.batch_id == batch_id
                )
            ).scalar_one_or_none()
            if stored is not None:
                return None, stored
        # We hold the lock, so any other "running" row belongs to a process that died.
        session.execute(
            update(SyncRun)
            .where(SyncRun.data_source_id == ctx.data_source_id, SyncRun.status == "running")
            .values(status="failed", finished_at=func.now(), error="interrupted")
        )
        run = SyncRun(
            tenant_id=ctx.tenant_id,
            data_source_id=ctx.data_source_id,
            records_received=received,
            snapshot=snapshot,
        )
        if raw_payload is not None:  # assigning None would store JSON null
            run.raw_payload = prepare_raw(raw_payload)
        session.add(run)
        session.flush()
        return run.id, {}


def _finalize(
    ctx: _Context, engine: Engine, run_id: uuid.UUID, batch_id: str | None, completed: bool
) -> None:
    result = ctx.result
    result.errors.sort(key=lambda e: e["row"])
    result.warnings.sort(key=lambda w: w["row"])
    done = result.created + result.updated + result.unchanged
    if not completed or (result.rejected and not done):
        status = "failed"
    else:
        status = "partial" if result.rejected else "succeeded"
    summary = [f"row {e['row']}: {e['code']}" for e in result.errors[:MAX_SUMMARY]]
    if not completed:
        summary.insert(0, "interrupted")
    counts = {
        "created": result.created,
        "updated": result.updated,
        "unchanged": result.unchanged,
        "rejected": result.rejected,
        "missing_flagged": result.missing_flagged,
        "missing_cleared": result.missing_cleared,
    }
    # A fresh connection: the ingest connection may be the thing that broke.
    bind = engine if ctx.connection.invalidated else ctx.connection
    with tenant_session(ctx.tenant_id, engine=bind) as session:
        session.execute(
            update(SyncRun)
            .where(SyncRun.id == run_id)
            .values(
                status=status,
                finished_at=func.now(),
                records_changed=result.created + result.updated,
                created_count=result.created,
                updated_count=result.updated,
                unchanged_count=result.unchanged,
                rejected_count=result.rejected,
                error="; ".join(summary) or None,
                # Only a completed run may be replayed; a crashed one must be retried.
                batch_id=batch_id if completed else None,
                result=asdict(result) if completed else None,
            )
        )
        if completed:
            values = {"last_error": None if status == "succeeded" else status}
            if status != "failed":
                values["last_synced_at"] = func.now()
            session.execute(
                update(DataSource).where(DataSource.id == ctx.data_source_id).values(**values)
            )
    with tenant_session(ctx.tenant_id, engine=bind) as session:
        record_event(
            session,
            tenant_id=ctx.tenant_id,
            action="ingest.batch",
            entity="sync_run",
            entity_id=run_id,
            after={"status": status, **counts},
        )


def ingest_batch(
    tenant_id: uuid.UUID | str,
    data_source_id: uuid.UUID | str,
    batch: Sequence[object],
    *,
    snapshot: bool = False,
    batch_id: str | None = None,
    raw_payload: object = None,
    engine: Engine | None = None,
) -> IngestResult:
    """``snapshot=True`` means: this batch is EVERYTHING the data source holds."""
    if len(batch) > MAX_BATCH:
        raise BatchTooLarge(f"a batch holds at most {MAX_BATCH} records")
    if batch_id is not None:
        batch_id = n.source_id(batch_id)
    tenant = uuid.UUID(str(tenant_id))
    source = uuid.UUID(str(data_source_id))
    engine = engine or get_engine()
    key = {"key": f"ingest:{tenant}:{source}"}

    failed = False
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT pg_advisory_lock(hashtextextended(:key, 0))"), key)
            connection.commit()
            try:
                return _run(
                    engine, connection, tenant, source, batch, batch_id, snapshot, raw_payload
                )
            finally:
                if not connection.invalidated:
                    connection.rollback()
                    connection.execute(
                        text("SELECT pg_advisory_unlock(hashtextextended(:key, 0))"), key
                    )
                    connection.commit()
    except IngestFailed:
        raise
    except Exception:
        failed = True
    if failed:  # raised outside the handler: nothing is chained
        raise IngestFailed("ingest failed; see the sync run for this data source")


def _run(
    engine, connection, tenant, source, batch, batch_id, snapshot, raw_payload
) -> IngestResult:
    result = IngestResult()
    with tenant_session(tenant, engine=connection) as session:
        kind = session.execute(
            select(DataSource.kind).where(DataSource.id == source)
        ).scalar_one_or_none()
    if kind is None:
        raise UnknownDataSource("data source not found for this tenant")
    ctx = _Context(
        tenant, source, "tally_sync" if kind == "tally" else "import", connection, result
    )
    run_id, stored = _start(ctx, len(batch), batch_id, snapshot, raw_payload)
    if run_id is None:
        return IngestResult(**stored)

    completed = False
    try:
        grouped = _validate(batch, result)
        _reject_duplicate_allocations(grouped, result)
        for record_type in ORDER:
            rows = grouped[record_type]
            for start in range(0, len(rows), CHUNK):
                _write_chunk(ctx, record_type, rows[start : start + CHUNK])
        _mark_missing(ctx, batch, snapshot)
        completed = True
    finally:
        _finalize(ctx, engine, run_id, batch_id, completed)
    return result


def _reject_duplicate_allocations(grouped: dict, result: IngestResult) -> None:
    seen, kept = set(), []
    for row, record in grouped[Allocation]:
        pair = (record.payment_source_id, record.invoice_source_id)
        if pair in seen:
            result.reject(row, record.source_id, Code.DUPLICATE_ALLOCATION)
        else:
            seen.add(pair)
            kept.append((row, record))
    grouped[Allocation] = kept
