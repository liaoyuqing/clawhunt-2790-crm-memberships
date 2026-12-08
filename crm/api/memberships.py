"""HTTP routes for CRM memberships.

Permission codes map to routes exactly as the IAM contract specifies:

    GET    /api/crm/memberships/{id}                      crm.membership.read
    GET    /api/crm/companies/{company_id}/memberships    crm.membership.read
    POST   /api/crm/memberships                           crm.membership.write
    PATCH  /api/crm/memberships/{id}                      crm.membership.write
    POST   /api/crm/memberships/{id}/renew                crm.membership.write
    DELETE /api/crm/memberships/{id}                      crm.membership.delete
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from crm.db import get_session
from crm.iam import Principal, require_delete, require_read, require_write
from crm.schemas import MembershipCreate, MembershipOut, MembershipRenew, MembershipUpdate
from crm.services import membership_service as service

router = APIRouter(prefix="/api/crm", tags=["crm-memberships"])


@router.post("/memberships", response_model=MembershipOut, status_code=status.HTTP_201_CREATED)
def create_membership(
    payload: MembershipCreate,
    principal: Principal = Depends(require_write),
    session: Session = Depends(get_session),
) -> MembershipOut:
    row = service.create_membership(session, principal, payload)
    return MembershipOut.model_validate(row)


@router.get("/memberships/{membership_id}", response_model=MembershipOut)
def get_membership(
    membership_id: uuid.UUID,
    principal: Principal = Depends(require_read),
    session: Session = Depends(get_session),
) -> MembershipOut:
    row = service.get_membership(session, principal, membership_id)
    return MembershipOut.model_validate(row)


@router.patch("/memberships/{membership_id}", response_model=MembershipOut)
def update_membership(
    membership_id: uuid.UUID,
    payload: MembershipUpdate,
    principal: Principal = Depends(require_write),
    session: Session = Depends(get_session),
) -> MembershipOut:
    row = service.update_membership(session, principal, membership_id, payload)
    return MembershipOut.model_validate(row)


@router.delete("/memberships/{membership_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_membership(
    membership_id: uuid.UUID,
    principal: Principal = Depends(require_delete),
    session: Session = Depends(get_session),
) -> Response:
    service.delete_membership(session, principal, membership_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/companies/{company_id}/memberships", response_model=list[MembershipOut])
def list_company_memberships(
    company_id: uuid.UUID,
    principal: Principal = Depends(require_read),
    session: Session = Depends(get_session),
) -> list[MembershipOut]:
    rows = service.list_company_memberships(session, principal, company_id)
    return [MembershipOut.model_validate(row) for row in rows]


@router.post(
    "/memberships/{membership_id}/renew",
    response_model=MembershipOut,
    status_code=status.HTTP_201_CREATED,
)
def renew_membership(
    membership_id: uuid.UUID,
    payload: MembershipRenew | None = None,
    principal: Principal = Depends(require_write),
    session: Session = Depends(get_session),
) -> MembershipOut:
    row = service.renew_membership(session, principal, membership_id, payload or MembershipRenew())
    return MembershipOut.model_validate(row)
