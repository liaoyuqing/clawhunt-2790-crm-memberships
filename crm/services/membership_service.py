"""Membership domain logic.

The service owns the transaction: each public function commits on success and
leaves the session clean on failure. Two database guards raise integrity errors
that are translated into 409 responses:

    exclusion constraint or overlap trigger  overlapping dates for one company (SQLSTATE 23P01)
    uq_membership_renewal_of                 a second live renewal of the same membership

The overlap guard is an EXCLUDE constraint when btree_gist is available and a
trigger with the same SQLSTATE otherwise; the mapping below accepts both.

Both guards are enforced by PostgreSQL, so the API stays correct under
concurrent writers. The service pre-checks as well: the sequential path then
returns the same envelope without relying on error text parsing, while the
database decision wins any race.
"""

from __future__ import annotations

import uuid
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from crm.errors import (
    ApiError,
    conflict_id_from_error,
    is_overlap_violation,
    membership_not_found,
)
from crm.iam import Principal
from crm.models import Membership
from crm.schemas import MembershipCreate, MembershipRenew, MembershipUpdate

DEFAULT_TERM_MONTHS = 12
STATUS_PENDING = "pending"
STATUS_ACTIVE = "active"

CONSTRAINT_RENEWAL_UNIQUE = "uq_membership_renewal_of"
SQLSTATE_OVERLAP = "23P01"
OVERLAP_DETAIL_PREFIX = "conflict_membership_id="


def add_months(value: date, months: int) -> date:
    """Calendar month arithmetic that clamps the day to the target month."""
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, monthrange(year, month)[1])
    return date(year, month, day)

def renewal_period(original_end: date, term_months: int = DEFAULT_TERM_MONTHS) -> tuple[date, date]:
    """Fixed renewal arithmetic: day after the old end, one more calendar term.

    The term is anchored on the contract end date, so the anniversary is kept
    when Feb 29 is clamped (old end 2028-02-29 -> 2029-02-28). The new start
    is always the day after the old end; the clamp never moves the old end.
    """
    start = original_end + timedelta(days=1)
    return start, add_months(original_end, term_months)


def ranges_overlap(a_start: date, a_end: date, b_start: date, b_end: date) -> bool:
    """Inclusive period overlap, the exact predicate the SQL guards enforce.

    Adjacent periods (a_end + 1 day == b_start) do not overlap, and a
    zero-length period still overlaps a period that contains its single day.
    """
    return a_start <= b_end and b_start <= a_end


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _next_timestamp(previous: datetime | None) -> datetime:
    now = _now()
    if previous is not None and now <= previous:
        return previous + timedelta(microseconds=1)
    return now


def _validate_period(start: date, end: date) -> None:
    if end < start:
        raise ApiError(
            422,
            "CRM_MEMBERSHIP_INVALID_PERIOD",
            "end_date must not be earlier than start_date",
            {"start_date": start.isoformat(), "end_date": end.isoformat()},
        )


def _constraint_name(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


def _overlap_violation(exc: IntegrityError) -> bool:
    """True for both guard shapes: EXCLUDE violation and the trigger's raise."""
    return is_overlap_violation(exc)


def _conflict_id_from_error(exc: IntegrityError) -> uuid.UUID | None:
    value = conflict_id_from_error(exc)
    return None if value is None else uuid.UUID(value)


def _load(session: Session, principal: Principal, membership_id: uuid.UUID) -> Membership:
    row = session.get(Membership, membership_id)
    if row is None or row.org_id != principal.org_id or row.deleted_at is not None:
        raise membership_not_found(membership_id)
    return row


def _find_conflict(
    session: Session,
    org_id: uuid.UUID,
    company_id: uuid.UUID,
    start: date,
    end: date,
    exclude_id: uuid.UUID | None = None,
) -> Membership | None:
    statement = select(Membership).where(
        Membership.org_id == org_id,
        Membership.company_id == company_id,
        Membership.deleted_at.is_(None),
        Membership.start_date <= end,
        Membership.end_date >= start,
    )
    if exclude_id is not None:
        statement = statement.where(Membership.id != exclude_id)
    statement = statement.order_by(Membership.start_date, Membership.id).limit(1)
    return session.execute(statement).scalars().first()


def _raise_overlap(
    session: Session,
    org_id: uuid.UUID,
    company_id: uuid.UUID,
    start: date,
    end: date,
    exclude_id: uuid.UUID | None = None,
    conflict: Membership | None = None,
    error: IntegrityError | None = None,
) -> None:
    conflict_id: uuid.UUID | None = None
    if error is not None:
        candidate = _conflict_id_from_error(error)
        if candidate is not None:
            row = session.get(Membership, candidate)
            if row is not None and row.org_id == org_id:
                conflict_id = candidate
    if conflict_id is None:
        if conflict is None:
            conflict = _find_conflict(session, org_id, company_id, start, end, exclude_id)
        conflict_id = None if conflict is None else conflict.id
    details = {
        "company_id": str(company_id),
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "conflict_membership_id": None if conflict_id is None else str(conflict_id),
    }
    raise ApiError(
        409,
        "CRM_MEMBERSHIP_OVERLAP",
        "membership dates overlap an existing membership for this company",
        details,
    )


def _raise_already_renewed(session: Session, original_id: uuid.UUID) -> None:
    existing = session.execute(
        select(Membership).where(
            Membership.renewal_of_id == original_id,
            Membership.deleted_at.is_(None),
        )
    ).scalars().first()
    details = {"renewal_of_id": str(original_id)}
    if existing is not None:
        details["renewal_id"] = str(existing.id)
    raise ApiError(
        409,
        "CRM_MEMBERSHIP_ALREADY_RENEWED",
        "this membership already has a live renewal record",
        details,
    )


def _raise_renew_conflict(
    session: Session,
    org_id: uuid.UUID,
    company_id: uuid.UUID,
    start: date,
    end: date,
    original_id: uuid.UUID,
    error: IntegrityError | None = None,
) -> None:
    """A renewal may hit either guard; a live renewal is the more specific one."""
    live = session.execute(
        select(Membership.id).where(
            Membership.renewal_of_id == original_id,
            Membership.deleted_at.is_(None),
        )
    ).first()
    if live is not None:
        _raise_already_renewed(session, original_id)
    _raise_overlap(session, org_id, company_id, start, end, error=error)


def create_membership(
    session: Session, principal: Principal, payload: MembershipCreate
) -> Membership:
    _validate_period(payload.start_date, payload.end_date)
    row = Membership(
        org_id=principal.org_id,
        site_id=principal.site_id,
        company_id=payload.company_id,
        tier=payload.tier,
        start_date=payload.start_date,
        end_date=payload.end_date,
        seat_count=payload.seat_count,
        annual_fee_fen=payload.annual_fee_fen,
        contract_id=payload.contract_id,
        status=STATUS_PENDING,
        created_by=principal.user_id,
        created_at=_now(),
        updated_at=_now(),
    )
    existing = _find_conflict(
        session, principal.org_id, payload.company_id, payload.start_date, payload.end_date
    )
    if existing is not None:
        _raise_overlap(
            session,
            principal.org_id,
            payload.company_id,
            payload.start_date,
            payload.end_date,
            conflict=existing,
        )

    session.add(row)
    try:
        session.flush()
    except IntegrityError as exc:
        company_id = payload.company_id
        start, end = payload.start_date, payload.end_date
        session.rollback()
        if _overlap_violation(exc):
            _raise_overlap(session, principal.org_id, company_id, start, end, error=exc)
        raise
    session.commit()
    session.refresh(row)
    return row


def get_membership(
    session: Session, principal: Principal, membership_id: uuid.UUID
) -> Membership:
    return _load(session, principal, membership_id)


def list_company_memberships(
    session: Session, principal: Principal, company_id: uuid.UUID
) -> list[Membership]:
    statement = (
        select(Membership)
        .where(
            Membership.org_id == principal.org_id,
            Membership.company_id == company_id,
            Membership.deleted_at.is_(None),
        )
        .order_by(Membership.start_date.desc(), Membership.id.desc())
    )
    return list(session.execute(statement).scalars().all())


def update_membership(
    session: Session, principal: Principal, membership_id: uuid.UUID, payload: MembershipUpdate
) -> Membership:
    row = _load(session, principal, membership_id)
    expected = payload.updated_at
    if row.updated_at != expected:
        raise ApiError(
            409,
            "CRM_MEMBERSHIP_VERSION_CONFLICT",
            "updated_at does not match the stored version; re-read the membership and retry",
            {
                "membership_id": str(row.id),
                "expected_updated_at": expected.isoformat(),
                "current_updated_at": row.updated_at.isoformat(),
            },
        )

    changes = payload.model_dump(exclude_unset=True, exclude={"updated_at"})
    new_start = changes.get("start_date", row.start_date)
    new_end = changes.get("end_date", row.end_date)
    _validate_period(new_start, new_end)

    conflict = _find_conflict(
        session,
        principal.org_id,
        row.company_id,
        new_start,
        new_end,
        exclude_id=membership_id,
    )
    if conflict is not None:
        _raise_overlap(
            session,
            principal.org_id,
            row.company_id,
            new_start,
            new_end,
            exclude_id=membership_id,
            conflict=conflict,
        )

    for field, value in changes.items():
        setattr(row, field, value)
    row.updated_at = _next_timestamp(row.updated_at)

    company_id = row.company_id
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        if _overlap_violation(exc):
            _raise_overlap(
                session,
                principal.org_id,
                company_id,
                new_start,
                new_end,
                exclude_id=membership_id,
                error=exc,
            )
        raise
    session.commit()
    session.refresh(row)
    return row


def delete_membership(
    session: Session, principal: Principal, membership_id: uuid.UUID
) -> None:
    row = _load(session, principal, membership_id)
    if row.status != STATUS_PENDING:
        raise ApiError(
            409,
            "CRM_MEMBERSHIP_NOT_DELETABLE",
            "only pending memberships can be deleted",
            {"membership_id": str(row.id), "status": row.status},
        )
    now = _now()
    row.deleted_at = now
    row.updated_at = now
    session.commit()


def renew_membership(
    session: Session, principal: Principal, membership_id: uuid.UUID, payload: MembershipRenew
) -> Membership:
    original = _load(session, principal, membership_id)
    original_id = original.id
    existing = session.execute(
        select(Membership.id).where(
            Membership.renewal_of_id == original_id,
            Membership.deleted_at.is_(None),
        )
    ).first()
    if existing is not None:
        _raise_already_renewed(session, original_id)

    start, default_end = renewal_period(original.end_date)
    if payload.end_date is not None:
        end = payload.end_date
        _validate_period(start, end)
    else:
        end = default_end

    existing_overlap = _find_conflict(session, principal.org_id, original.company_id, start, end)
    if existing_overlap is not None:
        _raise_renew_conflict(
            session, principal.org_id, original.company_id, start, end, original_id
        )

    tier = payload.tier if payload.tier is not None else original.tier
    if payload.annual_fee_fen is not None:
        annual_fee_fen = payload.annual_fee_fen
    else:
        annual_fee_fen = original.annual_fee_fen

    row = Membership(
        org_id=original.org_id,
        site_id=original.site_id,
        company_id=original.company_id,
        tier=tier,
        start_date=start,
        end_date=end,
        seat_count=original.seat_count,
        annual_fee_fen=annual_fee_fen,
        contract_id=None,
        renewal_of_id=original_id,
        status=STATUS_PENDING,
        created_by=principal.user_id,
        created_at=_now(),
        updated_at=_now(),
    )
    company_id = original.company_id
    session.add(row)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        constraint = _constraint_name(exc)
        if constraint == CONSTRAINT_RENEWAL_UNIQUE or _overlap_violation(exc):
            _raise_renew_conflict(
                session, principal.org_id, company_id, start, end, original_id, error=exc
            )
        raise
    session.commit()
    session.refresh(row)
    return row