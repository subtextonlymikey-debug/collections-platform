# Tenants: company profile, settings and holidays (P4)

Status of this document: complete for P4 (data model, validation, request parsing, the service
layer, the contact-window helper, the endpoints, security events, tenant status, the operator tool
and the demo). See `docs/p4-open-questions.md` for the decisions behind it.

A tenant is one client business with its own users and data. P4 gives each tenant a company
profile, a set of settings other parts will read, and a holiday list. It sends nothing and shows
no screen.

## Data model (migration 0011, additive)

All three tables follow the "Adding a table" checklist in `docs/database.md`: `tenant_id`,
tenant-safe composite foreign keys, row level security enabled **and forced**, grants, an
`updated_at` trigger. Existing tenants are **backfilled** by the migration; new tenants get their
rows from the operator tool. Dev seeds create them too.

| Table | Rows | Important columns |
|---|---|---|
| `tenant_profile` | exactly one per tenant (unique `tenant_id`) | `legal_name`, `display_name`, `gstin`, `pan` (both optional), address (`address_line1/2`, `city`, `state_code`, `pincode`), `contact_phone`, `contact_email`, `brand_color`, `logo` + `logo_content_type`, `version`, `updated_by` |
| `tenant_settings` | exactly one per tenant | `timezone`, `default_language`, `default_credit_days`, `financial_year_start_month`, `contact_window_start/end`, `contact_days_mask`, `version`, `updated_by` |
| `tenant_holidays` | up to 200 per tenant | `holiday_date`, `name`; unique `(tenant_id, holiday_date)` |

* **`version`** starts at 1 and is bumped by a **database trigger** on every UPDATE (client cannot
  choose it). It is the ETag: an edit is `UPDATE ... WHERE version = :if_match`; zero rows changed
  means someone else edited first (HTTP 412).
* **`contact_days_mask`** stores the permitted weekdays as a 7-bit number (Monday = bit 0;
  default 63 = Monday to Saturday). The CHECK `BETWEEN 1 AND 127` makes "no day allowed"
  impossible to store. The API will show a list of ISO weekdays (Monday = 1 ... Sunday = 7).
* **Logo** is stored in `tenant_profile.logo` (bytea, at most 256 KB). The database also checks
  that the bytes start with a real PNG or JPEG signature that matches `logo_content_type`.
  The column is `deferred`, so reading a profile does not load the image.
* **Holiday cap:** a trigger refuses the 201st holiday. It first locks the tenant's settings row,
  so two simultaneous inserts cannot both pass (tested).
* `tenants.slug` is immutable. `tenants.name` and `tenant_profile.display_name` must stay equal
  (the code updates both in one transaction). The old `tenants.timezone` / `send_window_*`
  columns remain for compatibility; `tenant_settings` is the source of truth.

## Validation

Rules live once, in `app/tenants/validation.py` (pure functions that return the normalised value
or raise `ValidationFailure(field, message)`); every limit is a constant in
`app/tenants/limits.py`. The database repeats what SQL can check (`ck_tenant_*` constraints).

| Field | Rule | Normalised to |
|---|---|---|
| Any text | control characters removed, whitespace trimmed; Hindi/Marathi joiners kept | cleaned text |
| Names | 1 to 200 characters | |
| Address lines | at most 200 (line 2 optional) | |
| City | 1 to 100 | |
| GSTIN (optional) | 15 chars; state code 01-38, 97 or 99; characters 3-12 a valid PAN; 13th `1-9` or letter; 14th `Z`; 15th is the standard mod-36 check character | upper case |
| PAN (optional) | `AAAAA9999A` | upper case |
| State code | two digits 01 to 38 (question 5 in the open questions) | |
| Pincode | exactly 6 digits, first not 0 | |
| Phone | Indian mobile, 10 digits starting 6-9; accepts spaces, dashes, `+91`, `91`, `0` prefixes | `+91XXXXXXXXXX` |
| E-mail | valid format, local part at most 64, whole address at most 254 | lower case |
| Brand colour (optional) | `#RRGGBB` | upper case |
| Time zone | must exist in the system tz database | as given |
| Language | `en`, `hi`, `mr` | |
| Credit days | whole number 0 to 365 | |
| Financial year start | whole number 1 to 12 | |
| Contact window | start before end, both within **08:00 to 21:00**, at least 1 hour, one day | |
| Contact days | at least one ISO weekday (1 to 7) | sorted, de-duplicated |
| Holiday | a real date `YYYY-MM-DD`; name 1 to 100; at most 200 per tenant | |
| Logo | PNG or JPEG judged by the **file's first bytes** (not its name or declared type); the declared type must agree; 1 byte to 256 KB; SVG never | detected type |
| Slug (operator tool) | 3 to 40 chars, `a-z 0-9 -`, no leading/trailing hyphen, not reserved (`admin api www app root support static mail login help status`) | |

The platform window limits (08:00 / 21:00 / 1 hour) are constants in `limits.py` **and** repeated
in migration 0011's CHECKs. To change them, edit the constants **and add a new migration** that
replaces the CHECKs; never edit migration 0011.

## The contact-window helper

`app/tenants/contact_window.py`, pure (no database, no web code, no clock inside):

```python
from datetime import UTC, date, datetime, time
from app.tenants.contact_window import ContactSettings, contact_allowed

settings = ContactSettings(
    timezone="Asia/Kolkata", window_start=time(9, 0), window_end=time(19, 0),
    days=frozenset({1, 2, 3, 4, 5, 6}),          # Monday to Saturday (ISO weekdays)
)
holidays = {date(2026, 12, 8)}                   # a set of local dates
allowed, next_allowed_utc = contact_allowed(settings, holidays, datetime.now(UTC))
```

* Allowed only when the **local** weekday is permitted, the **local** date is not a holiday, and
  the local time satisfies `start <= time < end` (**start inclusive, end exclusive**: 09:00 is
  allowed, 19:00 is not).
* Allowed: returns `(True, at_utc)`. Not allowed: `(False, next)` where `next` is the start of
  the window on the next allowed local day, as an aware UTC datetime.
* Examples (Asia/Kolkata, 09:00-19:00, Mon-Sat, Monday 2026-12-07):

| Moment (local) | Holidays | Result |
|---|---|---|
| Mon 08:59 | none | not allowed, next Mon 09:00 |
| Mon 09:00 | none | allowed |
| Mon 18:59 | none | allowed |
| Mon 19:00 | none | not allowed, next Tue 09:00 |
| Mon 19:00 | Tue | not allowed, next **Wed** 09:00 |
| Mon 20:00 | Tue, Wed, Thu | not allowed, next **Fri** 09:00 |
| Sat 19:00 | none | not allowed, next **Mon** 09:00 (Sunday off) |
| Sun 12:00 | none | not allowed, next Mon 09:00 |

* **Daylight saving:** the next window start is built as local wall-clock time and then converted,
  so 09:00 stays 09:00 local across a clock change (New York: 13:00 UTC in summer, 14:00 UTC in
  winter). Tested around both 2026 changes.
* **Never loops forever:** if any weekday is enabled, an allowed date exists within
  `7 * (holidays + 1)` days, and the search stops there. If no weekday is enabled it raises
  `NothingAllowedError` immediately; validation and a database CHECK also prevent that state.
* A naive datetime, a window where start is not before end, or a weekday outside 1-7 raises
  `ValueError`.

## Request parsing and the service layer

The endpoints are thin: they call these, and map the exceptions to P3's error shape.

* `app/tenants/payloads.py` (pure): `parse_company`, `parse_settings`, `parse_holidays`,
  `parse_at_utc`, `format_etag`, `parse_if_match`. **Unknown fields are rejected**; `slug`, `plan`,
  `status`, `version`, `logo` and every id are in no allowed list, so a client cannot set them.
  PUT replaces the resource: required fields must be present, optional ones that are missing or
  blank are cleared (settings: all seven fields are required). Rule: if `state_code` and `gstin`
  are both set, the first two GSTIN digits must equal `state_code` (a GSTIN starting 97 or 99 is not
  tied to a state, so it never matches an address). Address stays optional.
* `app/tenants/service.py` (database): works on a session already scoped to one tenant
  (`tenant_session`), so another tenant's rows are invisible: `ResourceNotFound` (route: 404, never
  403). Every edit takes the version from `If-Match` and runs `UPDATE ... WHERE version = :v`: a
  stale version raises `StaleVersion` (route: 412) and changes nothing; no `If-Match` header is
  the route's 428. A save that changes nothing does not bump the version and returns
  `changed=False` (no security event). Every change returns a `Change` with only the changed
  fields, old and new, for the security event; the logo appears only as `{size, content_type}`.
  `display_name` and `tenants.name` are updated in the same transaction.
* Exceptions to map in the routes: `ResourceNotFound` 404, `StaleVersion` 412 (header missing 428),
  `HolidayExists` 409, `ValidationFailure` 422.
* `get_tenant` reads `tenants`, which the database lets any tenant read (only UPDATE is limited),
  so it must always be called with the caller's own tenant id from the token.

## Endpoints (`app/api/tenants.py`)

Reading needs `settings:read` (owner, accountant); changing needs `settings:manage` (owner only).
Everything is scoped to the caller's own tenant by the access token. No endpoint accepts a tenant
id, `slug`, `plan` or `status` from the client, and unknown fields are refused (422).

| Method and path | What |
|---|---|
| `GET /tenant` | Own tenant: name, slug, status, plan (read only) |
| `GET /company`, `PUT /company` | Company profile (`PUT` replaces all fields, `If-Match` required) |
| `PUT/GET/DELETE /company/logo` | PNG or JPEG, at most 256 KB, real file signature checked, no SVG |
| `GET /settings`, `PUT /settings` | Time zone, language, credit days, contact window and days |
| `GET /holidays`, `POST /holidays`, `DELETE /holidays/{date}` | `POST` takes one holiday or a list; at most 200 per tenant |
| `GET /settings/contact-window/check?at=<UTC time>` | Answers "may we contact customers at this moment, and if not, when next?" |

**Safe concurrent edits.** `GET` returns the version as an `ETag` (`"3"`). A `PUT` must send it as
`If-Match`: a stale version gets `412` (with the current `ETag`) and changes nothing; a missing
header gets `428`; a malformed one (including `*`) gets `422`.

**Errors** use P3's shape, `{"error": {"code", "message"}}`. A validation error names the field
and the rule and never echoes the submitted value. Another tenant's object is `404`, never `403`.
Every response here is `Cache-Control: no-store`; the logo is also `nosniff` and `inline`.

## Security events

Every change that really changes something records one event in the same transaction as the
change: `company.updated`, `company.logo_set`, `company.logo_removed`, `settings.updated`,
`holiday.added`, `holiday.removed`. `before`/`after` hold only the fields that changed (all are
non-secret). For the logo only its size and content type are recorded, never the bytes. A request
that changes nothing records nothing and keeps the version.

## Tenant status

`tenants.status` is `active` or `suspended`. P3's authentication checks it on every request:
a suspended tenant's access tokens and API keys are refused at once, nobody can log in or refresh,
and re-activating restores access. The tenant's own API cannot change it (only the operator tool
can).

## Operator tool (owner database role)

Run in the one-shot `migrate` container, which holds the owner role. The `api` container never
has owner credentials.

```
docker compose run --rm migrate python -m app.cli create-tenant --slug acme --name "Acme" \
    --owner-email you@acme.in            # asks for the password; --password-stdin for scripts
docker compose run --rm migrate python -m app.cli suspend-tenant --slug acme
docker compose run --rm migrate python -m app.cli activate-tenant --slug acme
```

`create-tenant` creates the tenant, its profile, its default settings and its first owner in ONE
transaction (all or nothing) and records `tenant.created` and `user.owner_created`. The slug is 3
to 40 characters of `a-z 0-9 -`, not starting or ending with a hyphen, and not reserved. The
password is never an argument, never printed and never logged. `suspend-tenant` and
`activate-tenant` record `tenant.suspended` / `tenant.activated` with the old and new status.

## Proof

`scripts/p4_demo.sh` prints a transcript from a fresh clone (profile and ETag edits, 412 and 428,
the contact window before and after a holiday, a logo upload and refused uploads, a viewer refused,
another tenant's data not found, a suspended tenant refused and then restored).

## Known gaps, by design

No public sign-up, no plan changes, no billing, and nothing is ever sent. Several-workspaces-per-
person is a later feature. See `docs/p4-open-questions.md` for the decisions behind this part.
