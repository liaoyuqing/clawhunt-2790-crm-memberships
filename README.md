# CRM memberships API (S2-CRM-011)

Membership CRUD plus one-click renewal for the membership-space CRM, built as a
FastAPI service over SQLAlchemy 2 and PostgreSQL 16.

* five endpoints from the ticket, plus a health probe
* date-overlap protection and renewal idempotency enforced by PostgreSQL, so
  concurrent writers cannot both commit a conflicting row
* optimistic locking through `updated_at`, soft delete, organization scoping,
  and the IAM stub with per-route permission codes

## Endpoints

| Method | Path | Permission | Success | Main failures |
| --- | --- | --- | --- | --- |
| POST | /api/crm/memberships | crm.membership.write | 201 | 422, 409 overlap |
| GET | /api/crm/memberships/{id} | crm.membership.read | 200 | 404, 401 |
| PATCH | /api/crm/memberships/{id} | crm.membership.write | 200 | 409 version, 409 overlap, 404, 422 |
| DELETE | /api/crm/memberships/{id} | crm.membership.delete | 204 | 409 not deletable, 404 |
| GET | /api/crm/companies/{company_id}/memberships | crm.membership.read | 200 | 401, 403 |
| POST | /api/crm/memberships/{id}/renew | crm.membership.write | 201 | 409 already renewed, 409 overlap, 404 |

Every failure returns one envelope, so a client branches on `code`:

```json
{"code": "CRM_MEMBERSHIP_OVERLAP", "message": "...", "details": {"conflict_membership_id": "..."}}
```

Codes: `CRM_MEMBERSHIP_NOT_FOUND` (404), `CRM_MEMBERSHIP_OVERLAP` (409),
`CRM_MEMBERSHIP_ALREADY_RENEWED` (409), `CRM_MEMBERSHIP_NOT_DELETABLE` (409),
`CRM_MEMBERSHIP_VERSION_CONFLICT` (409), `CRM_MEMBERSHIP_INVALID_PERIOD` (422),
`CRM_MEMBERSHIP_STATUS_IMMUTABLE` (422), `CRM_VALIDATION_ERROR` (422),
`FORBIDDEN` (403), `UNAUTHENTICATED` (401).

## Business rules

* A membership period is `[start_date, end_date]`, inclusive on both ends.
* Two live memberships of one company may not overlap. An overlap conflict
  always reports the id of the membership that occupies the period.
* `status` is owned by the status-flow ticket. Sending it to PATCH answers 422
  `CRM_MEMBERSHIP_STATUS_IMMUTABLE`; creating a record always starts `pending`.
* PATCH is optimistic: the body must carry `updated_at` from the last read. A
  stale value answers 409 with both the expected and the current timestamp.
* DELETE is a soft delete and only allowed while the record is `pending`.
* Renewal starts the day after the original `end_date`. The default term is
  twelve calendar months with month-end clamping, so
  `2026-01-01..2026-12-31` renews to `2027-01-01..2027-12-31` and
  `2025-03-01..2026-02-28` renews to `2026-03-01..2027-02-28`. Tier and fee are
  inherited unless the request overrides them; the new row is `pending` and
  points at its predecessor through `renewal_of_id`. A membership can have at
  most one live renewal: a second call answers 409
  `CRM_MEMBERSHIP_ALREADY_RENEWED`, which makes the endpoint idempotent in the
  sense that retrying never creates a duplicate.
* Every query is scoped by the caller organization; another organization's
  record is indistinguishable from a missing one (404).

## Database guards

`crm/ddl.py` is the single source of truth for the overlap guard, installed
both by the Alembic migration and by the test bootstrap.

* `trg_crm_membership_overlap` fires BEFORE INSERT OR UPDATE on the date range,
  takes a transaction-scoped advisory lock on the company, and raises SQLSTATE
  `23P01` (`exclusion_violation`) when another live membership overlaps. The
  exception DETAIL carries the conflicting membership id, which the service
  turns into the 409 payload as `details.conflict_membership_id`. The advisory lock is what serializes two
  concurrent writers: the second one sees the first committed row and fails
  instead of writing a duplicate.
* `uq_membership_renewal_of` is a partial unique index on `renewal_of_id`
  where the row is live, so two concurrent renewals can only produce one record.
* `ck_membership_period_order`, `ck_membership_seat_positive`,
  `ck_membership_fee_non_negative` and `ck_membership_status` are ordinary
  check constraints.

A native `EXCLUDE USING gist` constraint expresses the same overlap rule, but
it needs `btree_gist` for uuid equality and the deployment image does not ship
contrib. The trigger keeps the behaviour — including the SQLSTATE class — and
removes that dependency. Swapping it for the exclusion constraint later is a
one-migration change; no application code reads the guard.

## Layout

```
crm/errors.py                     error envelope
crm/models.py                     SQLAlchemy model, check constraints, indexes
crm/schemas.py                    request and response models
crm/iam.py                        IAM stand-in, Principal, permission dependencies
crm/db.py                         engine, session factory, request session
crm/ddl.py                        overlap trigger DDL
crm/services/membership_service.py domain logic (create/read/list/update/delete/renew)
crm/api/memberships.py            routes and permission wiring
crm/main.py                       app factory, error handlers, health probe
migrations/                       Alembic environment and revision 0001
tests/                            pytest suite on a real PostgreSQL 16 database
scripts/ac_evidence.py            per-acceptance-criteria transcript
docs/checks/                      recorded runs
```

## Setup

Python 3.11 or newer and a PostgreSQL 16 database the service may create a
schema in.

```bash
python -m venv .venv
source .venv/bin/activate          # PowerShell: .venv/Scripts/activate
pip install -r requirements.txt
```

Configuration is environment only; no credential is stored in the repository.

| Variable | Used by | Meaning |
| --- | --- | --- |
| DATABASE_URL | application, create_app_from_env | PostgreSQL URI the service connects with |
| TEST_DATABASE_URL | pytest, scripts/ac_evidence.py | PostgreSQL 16 database for the suite; the suite creates and drops its own schema |
| ALEMBIC_DATABASE_URL | migrations | optional override for the migration connection |
| PG_SCHEMA | migrations | schema migrations are applied to, default public |

The connection string is read from the environment and never logged.

## Run the tests

With `TEST_DATABASE_URL` pointing at the PostgreSQL 16 test database:

```bash
python -m pytest
```

The suite creates schema `crm2790_test`, installs the overlap trigger, truncates
between tests, and drops the schema afterwards. It does not touch other schemas.
Coverage is part of the default pytest options (`--cov=crm --cov-fail-under=80`).
The recorded clean-environment run is 69 passed, 94.63% coverage (see
`docs/checks/01-pytest-clean.log`).

## Run the acceptance evidence

With the same `TEST_DATABASE_URL`:

```bash
python -m scripts.ac_evidence
```

It prints one section per acceptance criterion with the request, the observed
status, the interesting body fields, and a PASS/FAIL line per check, then exits
0 only if every check passed. It runs in-process over the ASGI transport, uses
schema `crm2790_evidence`, and drops it on the way out.

## Apply the migration

With `ALEMBIC_DATABASE_URL` (or `DATABASE_URL`) and `PG_SCHEMA` set:

```bash
python -m alembic upgrade head
```

The environment creates the schema when it is missing and applies revision
`0001`, which creates the table, the check constraints, the partial unique
index, the overlap function and its trigger. `python -m alembic downgrade base`
removes the function and the table.

## Recorded runs

`docs/checks/` holds the runs made in a fresh virtual environment outside the
repository, in this order:

| File | Command | Result |
| --- | --- | --- |
| 00-environment.log | version probe | Python 3.11.9, PostgreSQL 16.16, `btree_gist` absent |
| 01-pytest-clean.log | `python -m pytest -q` | 69 passed, exit 0 |
| 02-ac-evidence.log | `python -m scripts.ac_evidence` | RESULT: PASS (28 checks), exit 0 |
| 03-alembic-upgrade.log | `python -m alembic upgrade head` | exit 0 |
| 04-alembic-current.log | `python -m alembic current` | `0001 (head)`, exit 0 |
| 05-alembic-downgrade.log | `python -m alembic downgrade base` | exit 0 |

Scripts used for the probe and for the reruns are not part of the repository;
every command above is the one a reviewer can run directly.

## IAM integration point

S2-IAM is not delivered yet, so `crm/iam.py` reads the caller from headers:
`X-User-Id` and `X-Org-Id` (required UUIDs), `X-Site-Id` (optional UUID) and
`X-Permissions` (comma separated codes). Routes depend on `Principal`
through `require_read`, `require_write` and `require_delete`; replacing the
header parsing with the real middleware leaves routes and services untouched.

## Known limits

* The list endpoint returns the full history of one company, as specified; no
  pagination.
* `contract_id` and `site_id` are stored as plain UUIDs; the contract and site
  services are other tickets.
* Status transitions belong to the status-flow ticket; this service only reads
  the column.
