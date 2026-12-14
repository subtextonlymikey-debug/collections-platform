# Ingest: canonical format (schema_version 1)

## Ownership rule
Source-owned fields (the ones below) are overwritten by later imports. Platform-owned fields are
never in the schema and never touched: whatsapp_opt_in, opt_in_source, opt_in_at, do_not_remind,
notes, tags, language, promise_to_pay_date, reminder state, disputes.
An import can never set opt-in to true.

Status: validation, hashing and database loading are built. Snapshot, raw payload and the CLI are not.

## Records
One JSON object per line with `type`. Every record has `source_id` (1 to 200 characters) and
optionally `source_updated_at` (timezone required). Unknown fields reject the record.

| type | required | optional |
|---|---|---|
| party | name | phone, email, gstin, pan, credit_days |
| invoice | party_source_id, invoice_number, invoice_date, due_date, original_amount, pending_amount, status | currency (INR) |
| payment | party_source_id, amount, method, received_at | external_id, reference |
| credit_note | party_source_id, number, amount, issued_on | invoice_source_id, reason |
| allocation | payment_source_id, invoice_source_id, amount | |

Money: up to 2 decimal places, never rounded, maximum 999999999999.99, no exponent.
A source cannot send status `disputed`. An omitted or null optional field means "no value".

## Error codes
`invalid_json`, `duplicate_key`, `line_too_long`, `unknown_type`, `unknown_field`, `platform_owned_field`, `missing_field`, `wrong_type`, `bad_characters`, `too_long`, `empty`, `bad_whitespace`, `phone_invalid`, `email_invalid`, `gstin_invalid`, `pan_invalid`, `pan_gstin_mismatch`, `money_invalid`, `money_precision`, `money_too_large`, `money_negative`, `money_not_positive`, `pending_above_original`, `date_invalid`, `timestamp_invalid`, `out_of_range`, `value_not_allowed`, `duplicate_source_id`, `duplicate_allocation`, `duplicate_external_id`, `unknown_party`, `unknown_invoice`, `unknown_payment`, `allocation_exceeds_payment`, `database_rejected`

## Loading
`from app.ingest.service import ingest_batch`, then
`ingest_batch(tenant_id, data_source_id, records, batch_id=None)` with up to 5,000 records.
Order: parties, invoices, payments, credit notes, allocations.

- A repeated `batch_id` returns the first result and writes nothing. A crashed run can be retried.
- Disputed invoices stay disputed unless the source says paid, cancelled or written_off.
- Soft-deleted records are not changed (warning `soft_deleted`).
- Only one ingest runs per data source at a time. A second one waits, up to the statement timeout.
- Warnings: `due_before_issue`, `soft_deleted`, `dispute_overridden_by_source`.

## For connector authors
Keep `source_id` identical for the same record on every run. Send amounts as strings:

    {"type":"invoice","source_id":"V-77","party_source_id":"L-12","invoice_number":"S/77",
     "invoice_date":"2026-11-01","due_date":"2026-12-01","original_amount":"1000.00",
     "pending_amount":"400.00","status":"partial"}

(Shown wrapped here; in a file it is one line.)
