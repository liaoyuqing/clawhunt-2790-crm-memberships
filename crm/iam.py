"""IAM stand-in for the S2-IAM ticket.

S2-IAM is not delivered yet, so the permission and organization context arrive
as request headers and are validated here. The dependency boundary is the same
one the real IAM middleware will populate:

    X-User-Id     caller UUID, stored as created_by
    X-Org-Id      organization UUID; every query is scoped by it
    X-Site-Id     optional site UUID
    X-Permissions comma separated permission codes

Swapping this module for real IAM middleware is the documented integration
point; no route or service code changes because both consume Principal.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from fastapi import Depends, Request

from crm.errors import ApiError

PERMISSION_READ = "crm.membership.read"
PERMISSION_WRITE = "crm.membership.write"
PERMISSION_DELETE = "crm.membership.delete"


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID | None
    permissions: frozenset[str]

    def has(self, permission: str) -> bool:
        return permission in self.permissions


def _parse_uuid(raw: str | None, header: str) -> uuid.UUID:
    if not raw:
        raise ApiError(
            401,
            "UNAUTHENTICATED",
            f"{header} header is required",
            {"header": header},
        )
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise ApiError(
            401,
            "UNAUTHENTICATED",
            f"{header} header is not a UUID",
            {"header": header},
        ) from None


def get_principal(request: Request) -> Principal:
    org_id = _parse_uuid(request.headers.get("X-Org-Id"), "X-Org-Id")
    user_id = _parse_uuid(request.headers.get("X-User-Id"), "X-User-Id")
    site_raw = request.headers.get("X-Site-Id")
    site_id = _parse_uuid(site_raw, "X-Site-Id") if site_raw else None
    raw_permissions = request.headers.get("X-Permissions", "")
    permissions = frozenset(
        item.strip() for item in raw_permissions.split(",") if item.strip()
    )
    return Principal(
        user_id=user_id,
        org_id=org_id,
        site_id=site_id,
        permissions=permissions,
    )


def require_permission(permission: str):
    def dependency(principal: Principal = Depends(get_principal)) -> Principal:
        if not principal.has(permission):
            raise ApiError(
                403,
                "FORBIDDEN",
                "the caller lacks the required permission",
                {"required_permission": permission},
            )
        return principal

    return dependency


require_read = require_permission(PERMISSION_READ)
require_write = require_permission(PERMISSION_WRITE)
require_delete = require_permission(PERMISSION_DELETE)
