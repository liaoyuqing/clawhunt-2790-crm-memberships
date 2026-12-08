"""Date overlap guard: the database EXCLUDE constraint drives 409 responses."""

from __future__ import annotations

import uuid

from tests.helpers import auth_headers, create_membership, error_code


def test_create_overlapping_membership_returns_409_with_conflict_id(client, headers):
    company_id = str(uuid.uuid4())
    existing = create_membership(
        client, headers, company_id=company_id, start_date="2026-01-01", end_date="2026-12-31"
    ).json()

    response = create_membership(
        client, headers, company_id=company_id, start_date="2026-06-01", end_date="2027-05-31"
    )

    assert response.status_code == 409
    assert error_code(response) == "CRM_MEMBERSHIP_OVERLAP"
    details = response.json()["details"]
    assert details["conflict_membership_id"] == existing["id"]
    assert details["start_date"] == "2026-06-01"
    assert details["end_date"] == "2027-05-31"


def test_create_contained_overlap_returns_409(client, headers):
    company_id = str(uuid.uuid4())
    existing = create_membership(
        client, headers, company_id=company_id, start_date="2026-01-01", end_date="2026-12-31"
    ).json()
    response = create_membership(
        client, headers, company_id=company_id, start_date="2026-03-01", end_date="2026-04-30"
    )
    assert response.status_code == 409
    assert response.json()["details"]["conflict_membership_id"] == existing["id"]


def test_create_adjacent_period_is_allowed(client, headers):
    company_id = str(uuid.uuid4())
    create_membership(
        client, headers, company_id=company_id, start_date="2026-01-01", end_date="2026-12-31"
    )
    response = create_membership(
        client, headers, company_id=company_id, start_date="2027-01-01", end_date="2027-12-31"
    )
    assert response.status_code == 201


def test_create_same_dates_for_another_company_is_allowed(client, headers):
    create_membership(client, headers, start_date="2026-01-01", end_date="2026-12-31")
    response = create_membership(
        client, headers, start_date="2026-01-01", end_date="2026-12-31"
    )
    assert response.status_code == 201


def test_create_after_soft_delete_frees_the_range(client, headers):
    company_id = str(uuid.uuid4())
    existing = create_membership(client, headers, company_id=company_id).json()
    assert client.delete(f"/api/crm/memberships/{existing['id']}", headers=headers).status_code == 204
    response = create_membership(
        client, headers, company_id=company_id, start_date="2026-01-01", end_date="2026-12-31"
    )
    assert response.status_code == 201


def test_patch_into_overlap_returns_409_with_conflict_id(client, headers):
    company_id = str(uuid.uuid4())
    first = create_membership(
        client, headers, company_id=company_id, start_date="2026-01-01", end_date="2026-12-31"
    ).json()
    second = create_membership(
        client, headers, company_id=company_id, start_date="2025-01-01", end_date="2025-12-31"
    ).json()

    response = client.patch(
        f"/api/crm/memberships/{second['id']}",
        headers=headers,
        json={"updated_at": second["updated_at"], "end_date": "2026-06-30"},
    )

    assert response.status_code == 409
    assert error_code(response) == "CRM_MEMBERSHIP_OVERLAP"
    assert response.json()["details"]["conflict_membership_id"] == first["id"]


def test_patch_non_overlapping_shift_succeeds(client, headers):
    company_id = str(uuid.uuid4())
    create_membership(
        client, headers, company_id=company_id, start_date="2026-01-01", end_date="2026-12-31"
    )
    second = create_membership(
        client, headers, company_id=company_id, start_date="2025-01-01", end_date="2025-12-31"
    ).json()
    response = client.patch(
        f"/api/crm/memberships/{second['id']}",
        headers=headers,
        json={"updated_at": second["updated_at"], "end_date": "2025-06-30"},
    )
    assert response.status_code == 200
    assert response.json()["end_date"] == "2025-06-30"


def test_renew_into_overlap_returns_409_with_conflict_id(client, headers):
    company_id = str(uuid.uuid4())
    original = create_membership(
        client, headers, company_id=company_id, start_date="2026-01-01", end_date="2026-12-31"
    ).json()
    blocker = create_membership(
        client, headers, company_id=company_id, start_date="2027-06-01", end_date="2028-05-31"
    ).json()

    response = client.post(
        f"/api/crm/memberships/{original['id']}/renew", headers=headers, json={}
    )

    assert response.status_code == 409
    assert error_code(response) == "CRM_MEMBERSHIP_OVERLAP"
    assert response.json()["details"]["conflict_membership_id"] == blocker["id"]


def test_patch_same_dates_does_not_conflict_with_itself(client, headers):
    created = create_membership(client, headers).json()
    response = client.patch(
        f"/api/crm/memberships/{created['id']}",
        headers=headers,
        json={"updated_at": created["updated_at"], "seat_count": 30},
    )
    assert response.status_code == 200
    assert response.json()["seat_count"] == 30
