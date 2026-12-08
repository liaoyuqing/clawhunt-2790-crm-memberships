"""One-click renewal: period arithmetic, inheritance and idempotency."""

from __future__ import annotations

import uuid

import pytest

from tests.helpers import READ_ONLY, auth_headers, create_membership, error_code


def _renew(client, headers, membership_id, payload=None):
    return client.post(
        f"/api/crm/memberships/{membership_id}/renew",
        headers=headers,
        json=payload if payload is not None else {},
    )


def test_renew_ac2_generates_next_year_pending_membership(client, headers, user_id):
    original = create_membership(
        client, headers, start_date="2026-01-01", end_date="2026-12-31"
    ).json()

    response = _renew(client, headers, original["id"])

    assert response.status_code == 201
    renewal = response.json()
    assert renewal["start_date"] == "2027-01-01"
    assert renewal["end_date"] == "2027-12-31"
    assert renewal["renewal_of_id"] == original["id"]
    assert renewal["status"] == "pending"
    assert renewal["company_id"] == original["company_id"]
    assert renewal["tier"] == original["tier"]
    assert renewal["annual_fee_fen"] == original["annual_fee_fen"]
    assert renewal["created_by"] == str(user_id)
    assert renewal["id"] != original["id"]


def test_renew_inherits_tier_and_fee_by_default(client, headers):
    original = create_membership(
        client, headers, tier="silver", annual_fee_fen=880000
    ).json()
    renewal = _renew(client, headers, original["id"]).json()
    assert renewal["tier"] == "silver"
    assert renewal["annual_fee_fen"] == 880000


def test_renew_accepts_overrides(client, headers):
    original = create_membership(client, headers).json()
    response = _renew(
        client,
        headers,
        original["id"],
        {"tier": "platinum", "annual_fee_fen": 2500000, "end_date": "2027-06-30"},
    )
    assert response.status_code == 201
    renewal = response.json()
    assert renewal["tier"] == "platinum"
    assert renewal["annual_fee_fen"] == 2500000
    assert renewal["start_date"] == "2027-01-01"
    assert renewal["end_date"] == "2027-06-30"


def test_renew_without_body_uses_defaults(client, headers):
    original = create_membership(client, headers).json()
    response = client.post(f"/api/crm/memberships/{original['id']}/renew", headers=headers)
    assert response.status_code == 201
    renewal = response.json()
    assert renewal["start_date"] == "2027-01-01"
    assert renewal["end_date"] == "2027-12-31"


def test_renew_twice_returns_already_renewed(client, headers):
    original = create_membership(client, headers).json()
    first = _renew(client, headers, original["id"])
    assert first.status_code == 201
    second = _renew(client, headers, original["id"])
    assert second.status_code == 409
    assert error_code(second) == "CRM_MEMBERSHIP_ALREADY_RENEWED"
    assert second.json()["details"]["renewal_id"] == first.json()["id"]
    assert second.json()["details"]["renewal_of_id"] == original["id"]


def test_renew_after_soft_deleting_the_renewal_is_allowed(client, headers):
    original = create_membership(client, headers).json()
    first = _renew(client, headers, original["id"]).json()
    assert client.delete(f"/api/crm/memberships/{first['id']}", headers=headers).status_code == 204
    second = _renew(client, headers, original["id"])
    assert second.status_code == 201
    assert second.json()["renewal_of_id"] == original["id"]


def test_renew_unknown_membership_is_not_found(client, headers):
    response = _renew(client, headers, str(uuid.uuid4()))
    assert response.status_code == 404
    assert error_code(response) == "CRM_MEMBERSHIP_NOT_FOUND"


def test_renew_other_org_is_not_found(client, org_id):
    original = create_membership(client, auth_headers(org_id)).json()
    response = _renew(client, auth_headers(uuid.uuid4()), original["id"])
    assert response.status_code == 404


def test_renew_soft_deleted_original_is_not_found(client, headers):
    original = create_membership(client, headers).json()
    client.delete(f"/api/crm/memberships/{original['id']}", headers=headers)
    response = _renew(client, headers, original["id"])
    assert response.status_code == 404


def test_renew_requires_write_permission(client, org_id):
    original = create_membership(client, auth_headers(org_id)).json()
    response = _renew(client, auth_headers(org_id, permissions=READ_ONLY), original["id"])
    assert response.status_code == 403


def test_renew_end_date_before_new_start_is_rejected(client, headers):
    original = create_membership(client, headers).json()
    response = _renew(client, headers, original["id"], {"end_date": "2026-12-31"})
    assert response.status_code == 422
    assert error_code(response) == "CRM_MEMBERSHIP_INVALID_PERIOD"


def test_renew_rejects_unknown_field(client, headers):
    original = create_membership(client, headers).json()
    response = _renew(client, headers, original["id"], {"start_date": "2027-01-01"})
    assert response.status_code == 422
    assert error_code(response) == "CRM_VALIDATION_ERROR"


def test_renew_clamps_to_month_end(client, headers):
    original = create_membership(
        client, headers, start_date="2025-03-01", end_date="2026-02-28"
    ).json()
    renewal = _renew(client, headers, original["id"]).json()
    assert renewal["start_date"] == "2026-03-01"
    assert renewal["end_date"] == "2027-02-28"


@pytest.mark.parametrize(
    ("original_start", "original_end", "expected_start", "expected_end"),
    [
        ("2026-01-01", "2026-12-31", "2027-01-01", "2027-12-31"),
        ("2025-03-01", "2026-02-28", "2026-03-01", "2027-02-28"),
        ("2025-04-01", "2026-04-30", "2026-05-01", "2027-04-30"),
        ("2025-01-01", "2026-01-31", "2026-02-01", "2027-01-31"),
        ("2027-03-01", "2028-02-29", "2028-03-01", "2029-02-28"),
        ("2027-01-01", "2027-02-28", "2027-03-01", "2028-02-28"),
    ],
)
def test_renew_calendar_month_boundaries(
    client, headers, original_start, original_end, expected_start, expected_end
):
    """start = original end + 1 day; end = add_months(original end, 12), day-clamped."""
    original = create_membership(
        client, headers, start_date=original_start, end_date=original_end
    ).json()
    response = _renew(client, headers, original["id"])
    assert response.status_code == 201
    renewal = response.json()
    assert renewal["start_date"] == expected_start
    assert renewal["end_date"] == expected_end


def test_renew_after_leap_day(client, headers):
    original = create_membership(
        client, headers, start_date="2027-12-01", end_date="2028-02-29"
    ).json()
    renewal = _renew(client, headers, original["id"]).json()
    assert renewal["start_date"] == "2028-03-01"
    assert renewal["end_date"] == "2029-02-28"
