"""SQLAlchemy models for CRM memberships.

The date-overlap guard lives in the database, not in application code, so two
concurrent writers cannot both commit overlapping memberships for one company.
It is a PL/pgSQL trigger (see crm/ddl.py) because the target PostgreSQL 16
image has no btree_gist extension, which an EXCLUDE constraint would need for
uuid equality; the trigger raises SQLSTATE 23P01, the same exclusion_violation
class psycopg reports for a real exclusion constraint.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

MEMBERSHIP_STATUSES = ("pending", "active", "expired", "cancelled")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Membership(Base):
    """A company membership record (one row per contracted period)."""

    __tablename__ = "memberships"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    company_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    tier: Mapped[str] = mapped_column(String(32), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    seat_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    annual_fee_fen: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    contract_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    renewal_of_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("memberships.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    created_by: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("end_date >= start_date", name="ck_membership_period_order"),
        CheckConstraint("seat_count > 0", name="ck_membership_seat_positive"),
        CheckConstraint("annual_fee_fen >= 0", name="ck_membership_fee_non_negative"),
        CheckConstraint(
            "status IN ('pending', 'active', 'expired', 'cancelled')",
            name="ck_membership_status",
        ),
        Index(
            "uq_membership_renewal_of",
            "renewal_of_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND renewal_of_id IS NOT NULL"),
        ),
        Index("ix_memberships_org_company_start", "org_id", "company_id", "start_date"),
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        return f"<Membership {self.id} company={self.company_id} {self.start_date}..{self.end_date}>"