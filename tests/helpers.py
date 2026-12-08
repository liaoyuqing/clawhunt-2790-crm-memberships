"""Shared request helpers for the test suite."""

from __future__ import annotations

import uuid
from typing import Any

ALL_PERMISSIONS = "crm.membership.read,crm.membership.write,crm.membership.delete"
READ_ONLY = "crm.membership.read"
WRITE_ONLY = "crm.membership.write"
DELETE_ONLY = "crm.membership.delete"


def auth_headers(
    org_id: uuid.UUID,
    user_id: uuid.UUID | None = None,
    permissions: str = ALL_PERMISSIONS,
) -> dict[str, str]:
    return {
        "X-Org-Id": str(org_id),
        "X-User-Id": str(user_id or uuid.uuid4()),
        "X-Permissions": permissions,
    }


def membership_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "company_id": str(uuid.uuid4()),
        "tier": "gold",
        "start_date": "2026-01-01",
        "end_date": "2026-12-31",
        "seat_count": 12,
        "annual_fee_fen": 1_200_000,
    }
    payload.update(overrides)
    return payload


def create_membership(client, headers: dict[str, str], **overrides: Any):
    return client.post(
        "/api/crm/memberships",
        json=membership_payload(**overrides),
        headers=headers,
    )


def error_code(response) -> str:
    return response.json()["code"]
