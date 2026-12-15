# Party manager (P7)

The one place that creates, edits, searches, de-duplicates, merges and deletes customers
("parties") and records their WhatsApp consent. It feeds P8 (invoicing), P19 (reminders) and P35
(the parties screens). Code: `backend/app/parties/` (service, rules), `backend/app/api/parties.py`
(HTTP). **Consent is the most important thing here:** a mistake can mean messaging someone who
never agreed.

## Who may do what
| Permission | Roles | Gives |
|---|---|---|
| `parties:read` | owner, accountant, staff, viewer | list, search, read, duplicates |
| `parties:write` | owner, accountant, staff | create, edit, delete, restore, record or revoke consent |
| `parties:merge` | owner, accountant | merge; also see deleted parties (`include_deleted`, reading or restoring one) |

An API key cannot reach these endpoints. The tenant always comes from the token. A party of
another tenant answers **404**, exactly like a missing one (row level security hides it).

## Fields
`name`, `phone` (Indian mobile, stored as `+91XXXXXXXXXX`), `email`, `gstin`, `credit_days`
(0 to 3650), `language` (`en`, `hi`, `mr`), `notes` (2000), `tags` (max 50, lower case, 40
characters each), `do_not_remind`. Phone, e-mail and name are normalised by the same functions
the importer uses (`app/ingest/normalize.py`), GSTIN by `app/tenants/validation.py`.

Every response shows: the fields above, `whatsapp_opt_in`, `opt_in_source`, `opt_in_at`,
**`can_message`** and **`can_message_reason`**, `managed_by_source`, `missing_from_source`,
`data_source_id`, `source_id`, `deleted_at`, `merged_into_id`, `version`, `etag`, timestamps.
Never `source_hash` and never the number a consent was recorded for.

### Who owns a field (D1)
* A party made in the platform (no `source_id`, or a data source of kind `manual`): every field
  is editable.
* An imported party: `name`, `phone`, `email`, `gstin`, `credit_days` belong to the source and
  are read-only. Sending a *different* value gives **409 `managed_by_source`** and changes
  nothing (the next import would undo it). Sending the value it already has is not an edit.
* `language`, `notes`, `tags`, `do_not_remind` and consent are platform-owned on every party and
  are never touched by an import.

## Endpoints
All under `/parties`. Bodies are strict JSON: unknown fields, repeated keys, `NaN`, NUL bytes and
hidden characters are refused (422).

| Method and path | Permission | Notes |
|---|---|---|
| `GET /parties` | read | list and search, see below |
| `GET /parties/duplicates` | read | `reason` (`phone`, `gstin`, `name`), `limit` (groups, 1 to 100, default 50) |
| `POST /parties/merge` | merge | `{"survivor_id", "merge_ids": [1 to 50 ids]}` |
| `POST /parties` | write | 201. `name` required. Cannot set consent or `do_not_remind` |
| `GET /parties/{id}` | read | `ETag: "<version>"` |
| `PATCH /parties/{id}` | write | `If-Match` required; only the fields sent change |
| `DELETE /parties/{id}` | write | soft delete |
| `POST /parties/{id}/restore` | write | clears `deleted_at` |
| `POST /parties/{id}/opt-in` | write | `{"source", "at"}` |
| `POST /parties/{id}/opt-out` | write | no body |

Not accepted anywhere in a create or PATCH body (422): `id`, `tenant_id`, `version`,
`deleted_at`, `merged_into_id`, `data_source_id`, `source_id`, `source_hash` and every consent
field (`whatsapp_opt_in`, `opt_in_source`, `opt_in_at`, `opt_in_phone`).

### Concurrency (D3)
Every row has a `version`, bumped by the database trigger `trg_parties_bump_version` on **every**
update (imports and merges too). `GET` returns it as `ETag`; `PATCH` must send it back as
`If-Match: "<version>"`. Missing: **428** `precondition_required`. Stale: **412**
`precondition_failed` with the current `ETag`. A no-op PATCH answers 200 with the same version
and writes no audit event.

### List and search (D6)
`GET /parties?q=&phone=&gstin=&language=&can_message=&do_not_remind=&tag=&include_deleted=&limit=&cursor=`

* Strict: an unknown or repeated parameter is a 422; `limit` is 1 to 100 (default 50);
  booleans are `true` or `false`.
* `q` is a case-insensitive **prefix** of the name (a range on `name_lower`, no `LIKE`, so `%`
  and `_` are plain characters). `phone` and `gstin` are exact (written in any usual format).
* `can_message=true|false` filters with the consent rule as SQL (a test proves it equals the
  Python rule for every combination).
* Order: name, then id. Keyset pagination: `next_cursor` holds only the id of the last row (no
  personal data in a URL). Rows inserted meanwhile cause no duplicates or gaps behind the
  cursor; a row *renamed* between two pages can be seen twice or missed.
* Deleted parties are hidden. `include_deleted=true` (owner and accountant only, else 403)
  shows live and deleted ones.
* Indexes (all start with `tenant_id`): `ix_parties_tenant_name_lower_pattern`
  (`text_pattern_ops`: a plain btree cannot serve a prefix search unless the collation is `C`),
  `ix_parties_tenant_phone_e164`, `ix_parties_tenant_gstin` (partial). Tests print the plans at
  20,000 parties.

## Consent (D2)
Consent is evidence tied to a phone number.

**Recording** (`POST /parties/{id}/opt-in`) is the only way to opt a party in. It needs:
* `source`, one of `customer_reply`, `signed_form`, `website_form`, `verbal_recorded`,
  `imported_confirmed` (enforced by a CHECK too; `legacy_unverified` exists only for rows older
  than P7 and is refused from clients);
* `at`, an ISO time **with a UTC offset**, not in the future, not before 2010;
* the acting user, taken from the token (kept in the audit event);
* a party with a phone (409 `phone_required`) that is not deleted (409 `party_deleted`).

It stores `whatsapp_opt_in`, `opt_in_source`, `opt_in_at` and **`opt_in_phone` = the phone the
party has right now**. It cannot be done through create, PATCH or an import.

**The rule** (`app/parties/consent.py`, `can_message`). We may message a party only if: it is
not deleted, it has a phone, `whatsapp_opt_in` is true, `opt_in_phone` equals the current phone,
and `do_not_remind` is false. Otherwise it answers false with ONE reason, the first rule that
fails in this order:

| `can_message_reason` | Meaning |
|---|---|
| `deleted` | soft-deleted (a merged party is always deleted) |
| `no_phone` | no phone number |
| `no_opt_in` | never opted in, or revoked |
| `phone_changed` | the consent was given for another number (a changed phone, also by an import) or before P7 recorded numbers |
| `do_not_remind` | the flag is on |

**Revoking** (`POST /parties/{id}/opt-out`) is allowed to every writer, also for a deleted
party. It clears `opt_in_source`, `opt_in_at` and `opt_in_phone`; the history stays in the audit
log (`party.opt_out`, with the previous source and time). Revoking twice is a no-op (no event).

**One code path.** `app.parties.service.record_opt_in` (all rules in `consent.check_opt_in`) and
`record_opt_out` are the only functions that write `whatsapp_opt_in`; a test fails if another
module starts to.

## Delete and restore (D5)
Delete is soft. It is refused with **409 `has_open_invoices`** while the party has live invoices
with status `open`, `partial` or `disputed` (the row is locked `FOR UPDATE` first, so an invoice
cannot be inserted meanwhile). Restore clears `deleted_at`; an import never does. A merged party
cannot be restored (409 `merged_party`).

## Merge (D4, D4b)
`POST /parties/merge` takes one survivor and 1 to 50 other parties of the same tenant. One
transaction:
1. lock the rows `FOR UPDATE` **in id order** (two merges can never deadlock each other); a party
   that is missing or belongs to another tenant makes the whole request 404 and changes nothing;
   a deleted party is 409 `party_deleted`;
2. move every invoice, payment and credit note to the survivor;
3. set `merged_into_id` on each merged party and soft-delete it (parties merged earlier into one
   of them are re-pointed to the survivor: never a chain);
4. apply the survivor rules.

| Survivor field | After the merge |
|---|---|
| `do_not_remind` | true if ANY party had it |
| `tags` | union (survivor first, then the others by id), max 50 |
| `notes` | joined with `\n---\n` (identical notes once), cut at 2000 characters |
| opt-in (all four fields) | **exactly as the survivor had it. Consent is never inherited**, not even for the same phone |
| `credit_days` and every source-owned field | as the survivor has them |

Nothing is deleted: merged rows stay (soft-deleted, with `merged_into_id`) and the moved row
counts are in the audit event. There is no unmerge in P7.

**Imports after a merge.** The source system keeps sending the merged party's `source_id`. The
importer (`_ids` in `app/ingest/service.py`) resolves it to the survivor, so new and changed
invoices land there, and an unchanged re-import moves nothing back.

If an import writes the same party at the very moment of a merge, PostgreSQL may abort one of
the two transactions as a deadlock; the merge then answers **503 `busy`** (retry), and an import
chunk retries record by record.

## Audit events (D7)
One event per change that really changed something, in the same transaction, never for a no-op:
`party.created`, `party.updated`, `party.deleted`, `party.restored`, `party.opt_in`,
`party.opt_out`, `party.merged`. `before` and `after` hold only the changed fields. **Personal
values (name, phone, e-mail, GSTIN, notes, the consent phone) are never stored: they appear as
`"[personal]"`.** The merge event holds ids and counts only. Nothing in the party code logs.

## Error codes
Shape: `{"error": {"code", "message"}}`, fixed text, never a submitted value, SQL or an internal id.

| Status | `code` | When |
|---|---|---|
| 401 / 403 | `not_authenticated`, `invalid_token` / `forbidden` | no token, or a token that is not a user token (an API key) / missing permission (also `include_deleted` by a non-privileged role) |
| 404 | `not_found` | missing, another tenant's, or deleted and not visible to this role |
| 409 | `managed_by_source` | edit of a source-owned field of an imported party |
| 409 | `has_open_invoices` | delete with open, partial or disputed invoices |
| 409 | `party_deleted` | edit, consent or merge on a deleted party; delete of a deleted party |
| 409 | `not_deleted` | restore of a party that is not deleted |
| 409 | `merged_party` | restore of a merged party |
| 409 | `phone_required` | consent for a party without a phone |
| 412 | `precondition_failed` | stale `If-Match` |
| 422 | `validation_error` | any refused field or parameter: `"<field>: <rule>"` |
| 422 | `database_rejected` | a database rule refused the change (parameters are never shown) |
| 428 | `precondition_required` | `If-Match` missing |
| 503 / 500 | `busy` / `storage_error` | deadlock or lock timeout (retry) / any other database failure |

## For the authors of P8 (invoicing)
* Create customers through `service.create_party(session, tenant_id, schemas.parse_create(body),
  Actor(user_id, client))` or `POST /parties`. They belong to the tenant's manual data source
  (found or created inside the transaction under an advisory lock, so there is one per tenant).
  Do not insert into `parties` yourself.
* Take `party_id` from a live party. Deleted and merged parties must not receive new invoices.
  A party with an open invoice cannot be deleted, so deleting is safe for you.
* A merge moves invoices, payments and credit notes by `party_id`. Do not cache a party id
  across requests; re-read it.
* Never write `whatsapp_opt_in`, `opt_in_*` or `merged_into_id`.

## For the authors of P19 (reminders)
* **Call the rule before every message, never from a cache:**
  `decision = consent.can_message(service.facts_of(row))` where `row` comes from
  `service.get_party(session, tenant_id, party_id, can_see_deleted=True)`. Send only if
  `decision.allowed`; log the `decision.reason` code (never the phone).
* To pick who to remind, filter with `service.can_message_clause()` (the same rule as SQL), and
  still call `can_message` on each row right before sending.
* For a customer's `STOP`, call `service.record_opt_out(session, tenant_id=..., party_id=...,
  actor=Actor())` (no user, so the audit event has none). It works for deleted parties and is
  idempotent. Do not set `do_not_remind` for a STOP; that flag is a staff decision.
* A changed phone (also by an import) ends the consent automatically (`phone_changed`); you need
  no extra check.
* Consent recorded before P7 never passes (`phone_changed`): it must be recorded again.

## Decisions taken in P7
See the pull request description ("Decisions"): the opt-in source list, the manual data source,
the error codes, the audit values of personal fields, and what each new column is for.
