"""Pure-logic tests: no database, no connection string, deterministic.

These run on any machine (``python -m pytest -q`` without TEST_DATABASE_URL)
and cover the same functions the PostgreSQL suite exercises end to end.
"""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import NoResultFound

from crm.api.errors import INTERNAL_CODE, map_db_error
from crm.errors import ApiError
from crm.services.membership_service import (
    add_months,
    ranges_overlap,
    renewal_period,
)

pytestmark = pytest.mark.offline


@pytest.mark.parametrize(
    ("original_end", "expected"),
    [
        ("2026-12-31", "2027-01-01..2027-12-31"),
        ("2027-01-31", "2027-02-01..2028-01-31"),
        ("2028-02-29", "2028-03-01..2029-02-28"),
        ("2027-02-28", "2027-03-01..2028-02-28"),
        ("2028-01-31", "2028-02-01..2029-01-31"),
        ("2028-02-28", "2028-02-29..2029-02-28"),
        ("2026-04-30", "2026-05-01..2027-04-30"),
    ],
)
def test_renewal_period_is_calendar_arithmetic(original_end, expected):
    start, end = renewal_period(date.fromisoformat(original_end))
    assert f"{start.isoformat()}..{end.isoformat()}" == expected


def test_renewal_period_is_not_start_plus_365_days():
    start, end = renewal_period(date(2026, 12, 31))
    assert start + timedelta(days=365) != end


def test_renewal_period_is_not_30_day_months():
    start, end = renewal_period(date(2026, 12, 31))
    assert start + timedelta(days=360) != end


def test_month_end_clamp_is_required_for_feb_29_start():
    start, _ = renewal_period(date(2028, 2, 28))
    assert start == date(2028, 2, 29)
    assert add_months(start, 12) == date(2029, 2, 28)
    with pytest.raises(ValueError):
        date(start.year + 1, start.month, start.day)


def test_map_db_error_trigger_sqlstate_with_conflict_detail():
    conflict = str(uuid4())
    exc = SimpleNamespace(
        orig=SimpleNamespace(
            sqlstate="23P01",
            diag=SimpleNamespace(message_detail=f"conflict_membership_id={conflict}"),
        )
    )
    status, code, details = map_db_error(exc)
    assert (status, code) == (409, "CRM_MEMBERSHIP_OVERLAP")
    assert details["conflict_membership_id"] == conflict


def test_map_db_error_direct_exclusion_violation():
    exc = SimpleNamespace(sqlstate="23P01", diag=SimpleNamespace(message_detail=None))
    status, code, _ = map_db_error(exc)
    assert (status, code) == (409, "CRM_MEMBERSHIP_OVERLAP")


@pytest.mark.parametrize("missing", [None, NoResultFound("no row")])
def test_map_db_error_missing_row_is_404(missing):
    status, code, _ = map_db_error(missing)
    assert (status, code) == (404, "CRM_MEMBERSHIP_NOT_FOUND")


def test_map_db_error_validation_is_422():
    class Payload(BaseModel):
        seat_count: int

    with pytest.raises(ValidationError) as caught:
        Payload(seat_count="many")
    status, code, details = map_db_error(caught.value)
    assert (status, code) == (422, "CRM_VALIDATION_ERROR")
    assert details["errors"]


def test_map_db_error_domain_422_passthrough():
    status, code, details = map_db_error(
        ApiError(422, "CRM_MEMBERSHIP_INVALID_PERIOD", "bad period", {"start_date": "2026-01-02"})
    )
    assert (status, code, details["start_date"]) == (422, "CRM_MEMBERSHIP_INVALID_PERIOD", "2026-01-02")


def test_map_db_error_duplicate_renewal_is_409():
    exc = IntegrityError(
        "INSERT",
        {},
        SimpleNamespace(diag=SimpleNamespace(constraint_name="uq_membership_renewal_of")),
    )
    assert map_db_error(exc)[:2] == (409, "CRM_MEMBERSHIP_ALREADY_RENEWED")


def test_map_db_error_unknown_is_500_without_sql():
    status, code, details = map_db_error(RuntimeError("SELECT * FROM memberships WHERE secret='x'"))
    assert (status, code) == (500, INTERNAL_CODE)
    assert "SELECT" not in str(details)


@pytest.mark.parametrize(
    ("a_start", "a_end", "b_start", "b_end", "expected"),
    [
        ("2026-01-01", "2026-05-31", "2026-06-01", "2026-06-30", False),
        ("2026-01-01", "2026-12-31", "2026-03-01", "2026-04-01", True),
        ("2026-01-01", "2026-06-30", "2026-06-01", "2026-12-31", True),
        ("2026-01-01", "2026-02-01", "2026-03-01", "2026-04-01", False),
        ("2026-06-30", "2026-06-30", "2026-06-30", "2026-07-31", True),
        ("2026-01-01", "2026-01-01", "2026-01-02", "2026-02-01", False),
        ("2026-06-01", "2026-12-31", "2026-01-01", "2026-06-30", True),
    ],
)
def test_ranges_overlap_truth_table(a_start, a_end, b_start, b_end, expected):
    assert (
        ranges_overlap(
            date.fromisoformat(a_start),
            date.fromisoformat(a_end),
            date.fromisoformat(b_start),
            date.fromisoformat(b_end),
        )
        is expected
    )
