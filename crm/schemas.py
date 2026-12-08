"""Pydantic schemas for the membership endpoints.

Money is always an integer amount of fen. Dates are calendar dates without a
time zone. PATCH rejects unknown fields (extra="forbid"), which is what turns a
status field into 422 CRM_MEMBERSHIP_STATUS_IMMUTABLE.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TIER_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class MembershipCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company_id: uuid.UUID
    tier: str = Field(pattern=TIER_PATTERN)
    start_date: date
    end_date: date
    seat_count: int = Field(default=1, ge=1, le=100_000)
    annual_fee_fen: int = Field(default=0, ge=0)
    contract_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _period_is_ordered(self) -> "MembershipCreate":
        if self.end_date < self.start_date:
            raise ValueError("end_date must not be earlier than start_date")
        return self


class MembershipUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    updated_at: datetime
    tier: str | None = Field(default=None, pattern=TIER_PATTERN)
    start_date: date | None = None
    end_date: date | None = None
    seat_count: int | None = Field(default=None, ge=1, le=100_000)
    annual_fee_fen: int | None = Field(default=None, ge=0)
    contract_id: uuid.UUID | None = None

    @field_validator("updated_at")
    @classmethod
    def _updated_at_is_aware(cls, value: datetime) -> datetime:
        return _as_utc(value)

    @model_validator(mode="after")
    def _no_null_for_required_columns(self) -> "MembershipUpdate":
        nullable = {"contract_id"}
        for name in self.model_fields_set:
            if name in nullable:
                continue
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null; omit it to keep the current value")
        return self


class MembershipRenew(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tier: str | None = Field(default=None, pattern=TIER_PATTERN)
    end_date: date | None = None
    annual_fee_fen: int | None = Field(default=None, ge=0)


class MembershipOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID | None
    company_id: uuid.UUID
    tier: str
    start_date: date
    end_date: date
    seat_count: int
    annual_fee_fen: int
    status: Literal["pending", "active", "expired", "cancelled"]
    contract_id: uuid.UUID | None
    renewal_of_id: uuid.UUID | None
    created_at: datetime
    created_by: uuid.UUID
    updated_at: datetime
    deleted_at: datetime | None


class HealthOut(BaseModel):
    status: str
    database: str
