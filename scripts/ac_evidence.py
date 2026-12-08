"""Rerunnable per-AC evidence transcript.

The API is exercised in-process over the ASGI transport against a real
PostgreSQL 16 database pointed to by TEST_DATABASE_URL. A throwaway schema is
created, filled, and dropped, so running this twice in a row is safe and no
other schema is touched.

    $env:TEST_DATABASE_URL = <postgresql 16 uri>
    python -m scripts.ac_evidence

Every check prints the request, the observed status, and the interesting part
of the body. Exit code 0 means all checks passed.
"""

from __future__ import annotations

import json
import os
import sys
import uuid
import warnings

from starlette.exceptions import StarletteDeprecationWarning

warnings.filterwarnings("ignore", category=StarletteDeprecationWarning)

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from crm.db import Database
from crm.ddl import btree_gist_available, install_overlap_guard, mode_label
from crm.main import create_app
from crm.models import Base

SCHEMA = "crm2790_evidence"
ALL_PERMISSIONS = "crm.membership.read,crm.membership.write,crm.membership.delete"
BOUNDARY_CASES = (
    ("2026-01-01", "2026-12-31", "2027-01-01", "2027-12-31"),
    ("2025-03-01", "2026-02-28", "2026-03-01", "2027-02-28"),
    ("2025-04-01", "2026-04-30", "2026-05-01", "2027-04-30"),
    ("2025-01-01", "2026-01-31", "2026-02-01", "2027-01-31"),
    ("2027-03-01", "2028-02-29", "2028-03-01", "2029-02-28"),
    ("2027-01-01", "2027-02-28", "2027-03-01", "2028-02-28"),
)

failures: list[str] = []
checks = 0


def database_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        print("TEST_DATABASE_URL is not set")
        raise SystemExit(3)
    return url


def headers(org_id: uuid.UUID, permissions: str = ALL_PERMISSIONS) -> dict[str, str]:
    return {
        "X-Org-Id": str(org_id),
        "X-User-Id": str(uuid.uuid4()),
        "X-Permissions": permissions,
    }


def check(label: str, condition: bool, observed: object) -> None:
    global checks
    checks += 1
    if condition:
        print(f"  PASS {label} -> {observed}")
    else:
        failures.append(label)
        print(f"  FAIL {label} -> {observed}")


def brief(response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"{response.status_code} (empty body)"
    if isinstance(body, dict) and "code" in body:
        return f"{response.status_code} {body['code']} details={json.dumps(body['details'], sort_keys=True)}"
    return f"{response.status_code}"


def show(response) -> None:
    request = response.request
    print(f"  {request.method} {request.url.path} -> {brief(response)}")


def create(client, org_id, **overrides):
    payload = {
        "company_id": str(uuid.uuid4()),
        "tier": "gold",
        "start_date": "2026-01-01",
        "end_date": "2026-12-31",
        "seat_count": 12,
        "annual_fee_fen": 1200000,
    }
    payload.update(overrides)
    return client.post("/api/crm/memberships", json=payload, headers=headers(org_id))


def ac1_endpoint_matrix(client, engine) -> uuid.UUID:
    print("\n[AC1] every endpoint has a success and a failure case")
    org_id = uuid.uuid4()
    created = create(client, org_id)
    show(created)
    check("create 201", created.status_code == 201, brief(created))
    membership = created.json()

    fetched = client.get(f"/api/crm/memberships/{membership['id']}", headers=headers(org_id))
    show(fetched)
    check("get 200", fetched.status_code == 200, brief(fetched))

    listed = client.get(
        f"/api/crm/companies/{membership['company_id']}/memberships", headers=headers(org_id)
    )
    show(listed)
    check("list 200", listed.status_code == 200, len(listed.json()))

    patched = client.patch(
        f"/api/crm/memberships/{membership['id']}",
        json={"updated_at": membership["updated_at"], "seat_count": 20},
        headers=headers(org_id),
    )
    show(patched)
    check("patch 200", patched.status_code == 200, brief(patched))
    stale = client.patch(
        f"/api/crm/memberships/{membership['id']}",
        json={"updated_at": membership["updated_at"], "seat_count": 21},
        headers=headers(org_id),
    )
    show(stale)
    check("patch stale 409", stale.status_code == 409, brief(stale))

    unauthenticated = client.post("/api/crm/memberships", json={"company_id": str(uuid.uuid4())})
    show(unauthenticated)
    check("no identity 401", unauthenticated.status_code == 401, brief(unauthenticated))

    forbidden = create(client, org_id, tier="gold")
    readonly = client.get(
        "/api/crm/companies/" + str(uuid.uuid4()) + "/memberships",
        headers=headers(org_id, permissions="crm.membership.write"),
    )
    show(readonly)
    check("missing read permission 403", readonly.status_code == 403, brief(readonly))
    assert forbidden.status_code == 201

    invalid = create(client, org_id, tier="Gold")
    show(invalid)
    check("invalid tier 422", invalid.status_code == 422, brief(invalid))

    unknown = client.get(f"/api/crm/memberships/{uuid.uuid4()}", headers=headers(org_id))
    show(unknown)
    check("unknown id 404", unknown.status_code == 404, brief(unknown))

    dropped = client.delete(f"/api/crm/memberships/{membership['id']}", headers=headers(org_id))
    show(dropped)
    check("delete pending 204", dropped.status_code == 204, brief(dropped))
    return org_id


def ac2_renewal(client, org_id: uuid.UUID) -> None:
    print("\n[AC2] renewing 2026-01-01..2026-12-31 yields 2027-01-01..2027-12-31")
    created = create(client, org_id)
    original = created.json()
    print(f"  original: start={original['start_date']} end={original['end_date']} "
          f"status={original['status']} tier={original['tier']} fee={original['annual_fee_fen']}")
    renewed = client.post(
        f"/api/crm/memberships/{original['id']}/renew", json={}, headers=headers(org_id)
    )
    show(renewed)
    renewal = renewed.json()
    print(
        "  renewal: "
        f"start={renewal['start_date']} end={renewal['end_date']} "
        f"status={renewal['status']} renewal_of_id={renewal['renewal_of_id']} "
        f"tier={renewal['tier']} fee={renewal['annual_fee_fen']}"
    )
    check("renew 201", renewed.status_code == 201, brief(renewed))
    check("new start is day after original end", renewal["start_date"] == "2027-01-01",
          renewal["start_date"])
    check("default term is twelve months", renewal["end_date"] == "2027-12-31",
          renewal["end_date"])
    check("renewal_of_id points at the original", renewal["renewal_of_id"] == original["id"],
          renewal["renewal_of_id"])
    check("renewal starts pending", renewal["status"] == "pending", renewal["status"])
    check("tier and fee inherited", (renewal["tier"], renewal["annual_fee_fen"])
          == (original["tier"], original["annual_fee_fen"]),
          f"{renewal['tier']}/{renewal['annual_fee_fen']}")

    again = client.post(
        f"/api/crm/memberships/{original['id']}/renew", json={}, headers=headers(org_id)
    )
    show(again)
    check("second renewal 409", again.status_code == 409, brief(again))
    check("second renewal code", again.json()["code"] == "CRM_MEMBERSHIP_ALREADY_RENEWED",
          again.json()["code"])

    month_end = create(
        client, org_id, start_date="2025-03-01", end_date="2026-02-28"
    ).json()
    clamped = client.post(
        f"/api/crm/memberships/{month_end['id']}/renew", json={}, headers=headers(org_id)
    ).json()
    print(f"  month-end edge: {clamped['start_date']}..{clamped['end_date']}")
    check("month-end start", clamped["start_date"] == "2026-03-01", clamped["start_date"])
    check("month-end end", clamped["end_date"] == "2027-02-28", clamped["end_date"])


def ac2_boundaries(client, org_id: uuid.UUID) -> None:
    print("\n[AC2] renewal formula: start = original end + 1 day; end = add_months(original end, 12)")
    for original_start, original_end, expected_start, expected_end in BOUNDARY_CASES:
        original = create(
            client,
            org_id,
            company_id=str(uuid.uuid4()),
            start_date=original_start,
            end_date=original_end,
        ).json()
        renewed = client.post(
            f"/api/crm/memberships/{original['id']}/renew", json={}, headers=headers(org_id)
        ).json()
        label = f"boundary {original_start}..{original_end}"
        print(f"  {label} -> {renewed['start_date']}..{renewed['end_date']}")
        check(f"{label} start", renewed["start_date"] == expected_start, renewed["start_date"])
        check(f"{label} end", renewed["end_date"] == expected_end, renewed["end_date"])


def ac3_overlap(client, org_id: uuid.UUID) -> None:
    print("\n[AC3] overlapping periods are rejected with the conflicting membership id")
    company_id = str(uuid.uuid4())
    existing = create(client, org_id, company_id=company_id).json()
    overlapping = create(
        client,
        org_id,
        company_id=company_id,
        start_date="2026-06-01",
        end_date="2027-05-31",
    )
    show(overlapping)
    body = overlapping.json()
    print(f"  existing membership id: {existing['id']}")
    check("overlap 409", overlapping.status_code == 409, brief(overlapping))
    check("overlap code", body["code"] == "CRM_MEMBERSHIP_OVERLAP", body["code"])
    check("details carries conflict id",
          body["details"].get("conflict_membership_id") == existing["id"],
          body["details"].get("conflict_membership_id"))

    adjacent = create(
        client, org_id, company_id=company_id, start_date="2027-01-01", end_date="2027-12-31"
    )
    show(adjacent)
    check("adjacent period 201", adjacent.status_code == 201, brief(adjacent))


def ac4_delete(client, org_id: uuid.UUID, engine) -> None:
    print("\n[AC4] active memberships cannot be deleted, pending ones can")
    active = create(client, org_id).json()
    with engine.begin() as connection:
        connection.execute(
            text(f'UPDATE "{SCHEMA}".memberships SET status = :status WHERE id = :id'),
            {"status": "active", "id": uuid.UUID(active["id"])},
        )
    blocked = client.delete(f"/api/crm/memberships/{active['id']}", headers=headers(org_id))
    show(blocked)
    check("delete active 409", blocked.status_code == 409, brief(blocked))
    check("delete active code",
          blocked.json()["code"] == "CRM_MEMBERSHIP_NOT_DELETABLE",
          blocked.json()["code"])

    pending = create(client, org_id).json()
    removed = client.delete(f"/api/crm/memberships/{pending['id']}", headers=headers(org_id))
    show(removed)
    check("delete pending 204", removed.status_code == 204, brief(removed))
    gone = client.get(f"/api/crm/memberships/{pending['id']}", headers=headers(org_id))
    show(gone)
    check("soft-deleted row is gone from reads", gone.status_code == 404, brief(gone))


def main() -> int:
    url = database_url()
    admin = create_engine(url, isolation_level="AUTOCOMMIT", future=True)
    with admin.connect() as connection:
        connection.execute(text(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE'))
        connection.execute(text(f'CREATE SCHEMA "{SCHEMA}"'))
    engine = create_engine(url, future=True, connect_args={"options": f"-csearch_path={SCHEMA},public"})
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        mode = install_overlap_guard(connection, SCHEMA)
        available = btree_gist_available(connection)

    print("membership API acceptance evidence")
    print(f"database: PostgreSQL {engine.dialect.server_version_info}")
    print(f"overlap guard: {mode_label(mode)} (btree_gist available: {int(bool(available))})")
    check("overlap guard selected", mode in {"exclude", "trigger"}, mode_label(mode))
    try:
        client = TestClient(create_app(database=Database(engine)))
        org_id = ac1_endpoint_matrix(client, engine)
        ac2_renewal(client, org_id)
        ac2_boundaries(client, org_id)
        ac3_overlap(client, org_id)
        ac4_delete(client, org_id, engine)
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE'))
        admin.dispose()

    print()
    if failures:
        print(f"RESULT: FAIL ({len(failures)} of {checks} checks failed)")
        for label in failures:
            print(f"  - {label}")
        return 1
    print(f"RESULT: PASS ({checks} checks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
