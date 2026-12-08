"""CRUD coverage: every endpoint has success and failure cases."""

from __future__ import annotations

import uuid

import pytest

from tests.helpers import (
    ALL_PERMISSIONS,
    READ_ONLY,
    WRITE_ONLY,
    auth_headers,
    create_membership,
    error_code,
)


def test_healthz(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "postgresql"}


def test_create_membership_returns_pending_record(client, headers, org_id, user_id):
    company_id = uuid.uuid4()
    response = create_membership(client, headers, company_id=str(company_id))
    assert response.status_code == 201
    body = response.json()
    assert body["company_id"] == str(company_id)
    assert body["org_id"] == str(org_id)
    assert body["created_by"] == str(user_id)
    assert body["status"] == "pending"
    assert body["annual_fee_fen"] == 1200000
    assert body["renewal_of_id"] is None
    assert body["deleted_at"] is None
    assert body["start_date"] == "2026-01-01"
    assert body["end_date"] == "2026-12-31"


def test_create_without_write_permission_is_forbidden(client, org_id):
    headers = auth_headers(org_id, permissions=READ_ONLY)
    response = create_membership(client, headers)
    assert response.status_code == 403
    assert error_code(response) == "FORBIDDEN"
    assert response.json()["details"]["required_permission"] == "crm.membership.write"


def test_create_without_identity_is_unauthenticated(client):
    response = client.post("/api/crm/memberships", json={"company_id": str(uuid.uuid4())})
    assert response.status_code == 401
    assert error_code(response) == "UNAUTHENTICATED"


def test_create_with_malformed_org_header_is_unauthenticated(client, org_id):
    headers = auth_headers(org_id)
    headers["X-Org-Id"] = "not-a-uuid"
    response = create_membership(client, headers)
    assert response.status_code == 401
    assert response.json()["details"]["header"] == "X-Org-Id"


def test_create_inverted_period_is_validation_error(client, headers):
    response = create_membership(client, headers, start_date="2026-06-01", end_date="2026-05-31")
    assert response.status_code == 422
    assert error_code(response) == "CRM_VALIDATION_ERROR"


def test_create_rejects_unknown_status_field(client, headers):
    response = create_membership(client, headers, status="active")
    assert response.status_code == 422
    assert error_code(response) == "CRM_VALIDATION_ERROR"


@pytest.mark.parametrize(
    "overrides",
    [
        {"tier": "Gold"},
        {"seat_count": 0},
        {"seat_count": 100001},
        {"annual_fee_fen": -1},
        {"company_id": "not-a-uuid"},
    ],
)
def test_create_invalid_fields_are_rejected(client, headers, overrides):
    response = create_membership(client, headers, **overrides)
    assert response.status_code == 422
    assert error_code(response) == "CRM_VALIDATION_ERROR"


def test_get_membership_returns_record(client, headers):
    created = create_membership(client, headers).json()
    response = client.get(f"/api/crm/memberships/{created['id']}", headers=headers)
    assert response.status_code == 200
    assert response.json()["id"] == created["id"]


def test_get_other_org_membership_is_not_found(client, org_id):
    creator_headers = auth_headers(org_id)
    created = create_membership(client, creator_headers).json()
    other_headers = auth_headers(uuid.uuid4())
    response = client.get(f"/api/crm/memberships/{created['id']}", headers=other_headers)
    assert response.status_code == 404
    assert error_code(response) == "CRM_MEMBERSHIP_NOT_FOUND"
    assert response.json()["details"]["membership_id"] == created["id"]


def test_get_unknown_membership_is_not_found(client, headers):
    response = client.get(f"/api/crm/memberships/{uuid.uuid4()}", headers=headers)
    assert response.status_code == 404
    assert error_code(response) == "CRM_MEMBERSHIP_NOT_FOUND"


def test_get_malformed_id_is_validation_error(client, headers):
    response = client.get("/api/crm/memberships/not-a-uuid", headers=headers)
    assert response.status_code == 422
    assert error_code(response) == "CRM_VALIDATION_ERROR"


def test_get_requires_read_permission(client, org_id):
    creator_headers = auth_headers(org_id)
    created = create_membership(client, creator_headers).json()
    response = client.get(
        f"/api/crm/memberships/{created['id']}",
        headers=auth_headers(org_id, permissions=WRITE_ONLY),
    )
    assert response.status_code == 403
    assert response.json()["details"]["required_permission"] == "crm.membership.read"


def test_list_orders_by_start_date_descending(client, headers):
    company_id = str(uuid.uuid4())
    earliest = create_membership(
        client, headers, company_id=company_id, start_date="2024-01-01", end_date="2024-12-31"
    ).json()
    latest = create_membership(
        client, headers, company_id=company_id, start_date="2026-01-01", end_date="2026-12-31"
    ).json()
    middle = create_membership(
        client, headers, company_id=company_id, start_date="2025-01-01", end_date="2025-12-31"
    ).json()
    other_company = create_membership(client, headers).json()

    response = client.get(f"/api/crm/companies/{company_id}/memberships", headers=headers)
    assert response.status_code == 200
    ids = [item["id"] for item in response.json()]
    assert ids == [latest["id"], middle["id"], earliest["id"]]
    assert other_company["id"] not in ids


def test_list_excludes_soft_deleted(client, headers):
    company_id = str(uuid.uuid4())
    created = create_membership(client, headers, company_id=company_id).json()
    deleted = client.delete(f"/api/crm/memberships/{created['id']}", headers=headers)
    assert deleted.status_code == 204
    response = client.get(f"/api/crm/companies/{company_id}/memberships", headers=headers)
    assert response.status_code == 200
    assert response.json() == []


def test_list_unknown_company_returns_empty_list(client, headers):
    response = client.get(f"/api/crm/companies/{uuid.uuid4()}/memberships", headers=headers)
    assert response.status_code == 200
    assert response.json() == []


def test_list_other_org_company_returns_empty_list(client, org_id):
    created = create_membership(client, auth_headers(org_id)).json()
    response = client.get(
        f"/api/crm/companies/{created['company_id']}/memberships",
        headers=auth_headers(uuid.uuid4()),
    )
    assert response.status_code == 200
    assert response.json() == []


def test_list_requires_read_permission(client, org_id):
    response = client.get(
        f"/api/crm/companies/{uuid.uuid4()}/memberships",
        headers=auth_headers(org_id, permissions=WRITE_ONLY),
    )
    assert response.status_code == 403


def test_patch_updates_fields_and_bumps_updated_at(client, headers):
    created = create_membership(client, headers).json()
    response = client.patch(
        f"/api/crm/memberships/{created['id']}",
        headers=headers,
        json={
            "updated_at": created["updated_at"],
            "tier": "platinum",
            "seat_count": 20,
            "annual_fee_fen": 2400000,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["tier"] == "platinum"
    assert body["seat_count"] == 20
    assert body["annual_fee_fen"] == 2400000
    assert body["updated_at"] != created["updated_at"]
    assert body["status"] == "pending"


def test_patch_stale_updated_at_returns_409(client, headers):
    created = create_membership(client, headers).json()
    first = client.patch(
        f"/api/crm/memberships/{created['id']}",
        headers=headers,
        json={"updated_at": created["updated_at"], "seat_count": 15},
    )
    assert first.status_code == 200
    second = client.patch(
        f"/api/crm/memberships/{created['id']}",
        headers=headers,
        json={"updated_at": created["updated_at"], "seat_count": 16},
    )
    assert second.status_code == 409
    assert error_code(second) == "CRM_MEMBERSHIP_VERSION_CONFLICT"
    assert second.json()["details"]["current_updated_at"] == first.json()["updated_at"]


def test_patch_status_is_immutable(client, headers):
    created = create_membership(client, headers).json()
    response = client.patch(
        f"/api/crm/memberships/{created['id']}",
        headers=headers,
        json={"updated_at": created["updated_at"], "status": "active"},
    )
    assert response.status_code == 422
    assert error_code(response) == "CRM_MEMBERSHIP_STATUS_IMMUTABLE"


def test_patch_unknown_field_is_rejected(client, headers):
    created = create_membership(client, headers).json()
    response = client.patch(
        f"/api/crm/memberships/{created['id']}",
        headers=headers,
        json={"updated_at": created["updated_at"], "seat_total": 3},
    )
    assert response.status_code == 422
    assert error_code(response) == "CRM_VALIDATION_ERROR"


def test_patch_requires_updated_at(client, headers):
    created = create_membership(client, headers).json()
    response = client.patch(
        f"/api/crm/memberships/{created['id']}", headers=headers, json={"seat_count": 3}
    )
    assert response.status_code == 422


def test_patch_rejects_null_for_required_column(client, headers):
    created = create_membership(client, headers).json()
    response = client.patch(
        f"/api/crm/memberships/{created['id']}",
        headers=headers,
        json={"updated_at": created["updated_at"], "start_date": None},
    )
    assert response.status_code == 422
    assert error_code(response) == "CRM_VALIDATION_ERROR"


def test_patch_inverted_period_is_rejected(client, headers):
    created = create_membership(client, headers).json()
    response = client.patch(
        f"/api/crm/memberships/{created['id']}",
        headers=headers,
        json={"updated_at": created["updated_at"], "start_date": "2027-01-01"},
    )
    assert response.status_code == 422
    assert error_code(response) == "CRM_MEMBERSHIP_INVALID_PERIOD"


def test_patch_other_org_is_not_found(client, org_id):
    created = create_membership(client, auth_headers(org_id)).json()
    other_headers = auth_headers(uuid.uuid4())
    response = client.patch(
        f"/api/crm/memberships/{created['id']}",
        headers=other_headers,
        json={"updated_at": created["updated_at"], "seat_count": 3},
    )
    assert response.status_code == 404


def test_patch_requires_write_permission(client, org_id):
    created = create_membership(client, auth_headers(org_id)).json()
    response = client.patch(
        f"/api/crm/memberships/{created['id']}",
        headers=auth_headers(org_id, permissions=READ_ONLY),
        json={"updated_at": created["updated_at"], "seat_count": 3},
    )
    assert response.status_code == 403


def test_delete_pending_returns_204(client, headers):
    created = create_membership(client, headers).json()
    response = client.delete(f"/api/crm/memberships/{created['id']}", headers=headers)
    assert response.status_code == 204
    assert response.content == b""
    assert client.get(f"/api/crm/memberships/{created['id']}", headers=headers).status_code == 404


def test_delete_active_returns_409(client, headers, set_status):
    created = create_membership(client, headers).json()
    set_status(uuid.UUID(created["id"]), "active")
    response = client.delete(f"/api/crm/memberships/{created['id']}", headers=headers)
    assert response.status_code == 409
    assert error_code(response) == "CRM_MEMBERSHIP_NOT_DELETABLE"
    assert response.json()["details"]["status"] == "active"


def test_delete_twice_is_not_found_on_second_call(client, headers):
    created = create_membership(client, headers).json()
    assert client.delete(f"/api/crm/memberships/{created['id']}", headers=headers).status_code == 204
    second = client.delete(f"/api/crm/memberships/{created['id']}", headers=headers)
    assert second.status_code == 404


def test_delete_other_org_is_not_found(client, org_id):
    created = create_membership(client, auth_headers(org_id)).json()
    response = client.delete(
        f"/api/crm/memberships/{created['id']}",
        headers=auth_headers(uuid.uuid4(), permissions=ALL_PERMISSIONS),
    )
    assert response.status_code == 404


def test_delete_requires_delete_permission(client, org_id):
    created = create_membership(client, auth_headers(org_id)).json()
    response = client.delete(
        f"/api/crm/memberships/{created['id']}",
        headers=auth_headers(org_id, permissions=WRITE_ONLY + ",crm.membership.read"),
    )
    assert response.status_code == 403
    assert response.json()["details"]["required_permission"] == "crm.membership.delete"
