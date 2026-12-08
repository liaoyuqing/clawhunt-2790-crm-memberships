"""Deterministic, database-free checks for the CRM membership logic.

Run with ``python -m scripts.offline_check``. No environment variable is read
and no connection is opened: the checks import the same business functions the
API uses (renewal arithmetic, overlap predicate, database-error mapping) and
print one line per check. Exit code 0 only when every check passes.
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from types import SimpleNamespace
from uuid import uuid4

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


class _Payload(BaseModel):
    seat_count: int


def _fmt(period: tuple[date, date]) -> str:
    return f"{period[0].isoformat()}..{period[1].isoformat()}"


def _details_text(details: dict) -> str:
    return "|".join(f"{key}={value}" for key, value in sorted(details.items()))


RESULTS: list[bool] = []


def check(name: str, expect: object, actual: object) -> None:
    ok = expect == actual
    RESULTS.append(ok)
    print(f"CHECK|{name}|{expect}|{actual}|{'PASS' if ok else 'FAIL'}")


def renewal_checks() -> None:
    check("renew_12_months", "2027-01-01..2027-12-31", _fmt(renewal_period(date(2026, 12, 31))))
    check("renew_end_month_clamp", "2027-02-01..2028-01-31", _fmt(renewal_period(date(2027, 1, 31))))
    check("renew_leap_expiry", "2028-03-01..2029-02-28", _fmt(renewal_period(date(2028, 2, 29))))
    check("renew_common_year", "2027-03-01..2028-02-28", _fmt(renewal_period(date(2027, 2, 28))))
    check("renew_jan_31", "2028-02-01..2029-01-31", _fmt(renewal_period(date(2028, 1, 31))))
    check("renew_feb_29_start", "2028-02-29..2029-02-28", _fmt(renewal_period(date(2028, 2, 28))))
    check("renew_start_next_day", "2026-05-01..2027-04-30", _fmt(renewal_period(date(2026, 4, 30))))

    start, end = renewal_period(date(2026, 12, 31))
    check("negative_365_day_shortcut", "differs", "differs" if start + timedelta(days=365) != end else "same")
    check("negative_30x12_shortcut", "differs", "differs" if start + timedelta(days=360) != end else "same")
    leap_start = date(2028, 2, 29)
    try:
        date(leap_start.year + 1, leap_start.month, leap_start.day)
        naive = "valid"
    except ValueError:
        naive = "invalid"
    computed = add_months(leap_start, 12).isoformat()
    check("negative_no_month_clamp", "invalid;2029-02-28", f"{naive};{computed}")


def mapping_checks() -> None:
    conflict = str(uuid4())
    status, code, details = map_db_error(
        SimpleNamespace(orig=SimpleNamespace(sqlstate="23P01", diag=SimpleNamespace(message_detail=f"conflict_membership_id={conflict}")))
    )
    check("map_sqlstate_23p01", f"409|CRM_MEMBERSHIP_OVERLAP|{conflict}", f"{status}|{code}|{details.get('conflict_membership_id')}")

    direct = SimpleNamespace(sqlstate="23P01", diag=SimpleNamespace(message_detail=None))
    check("map_direct_overlap_error", "409|CRM_MEMBERSHIP_OVERLAP", f"{map_db_error(direct)[0]}|{map_db_error(direct)[1]}")

    status, code, _ = map_db_error(NoResultFound("no row"))
    check("map_missing_row", "404|CRM_MEMBERSHIP_NOT_FOUND", f"{status}|{code}")
    status, code, _ = map_db_error(None)
    check("map_empty_result", "404|CRM_MEMBERSHIP_NOT_FOUND", f"{status}|{code}")

    try:
        _Payload(seat_count="many")
    except ValidationError as exc:
        status, code, _ = map_db_error(exc)
    check("map_validation_error", "422|CRM_VALIDATION_ERROR", f"{status}|{code}")

    status, code, _ = map_db_error(ApiError(422, "CRM_MEMBERSHIP_INVALID_PERIOD", "bad period"))
    check("map_domain_422_passthrough", "422|CRM_MEMBERSHIP_INVALID_PERIOD", f"{status}|{code}")

    unique = IntegrityError("INSERT", {}, SimpleNamespace(diag=SimpleNamespace(constraint_name="uq_membership_renewal_of")))
    status, code, _ = map_db_error(unique)
    check("map_duplicate_renewal", "409|CRM_MEMBERSHIP_ALREADY_RENEWED", f"{status}|{code}")

    status, code, details = map_db_error(RuntimeError("SELECT * FROM memberships WHERE secret='x'"))
    check("map_unknown_no_sql_echo", f"500|{INTERNAL_CODE}|no-sql", f"{status}|{code}|{'no-sql' if 'SELECT' not in _details_text(details) else 'sql-leaked'}")


def overlap_checks() -> None:
    check("adjacent_not_overlap", False, ranges_overlap(date(2026, 1, 1), date(2026, 5, 31), date(2026, 6, 1), date(2026, 6, 30)))
    check("contained_overlap", True, ranges_overlap(date(2026, 1, 1), date(2026, 12, 31), date(2026, 3, 1), date(2026, 4, 1)))
    check("partial_overlap", True, ranges_overlap(date(2026, 1, 1), date(2026, 6, 30), date(2026, 6, 1), date(2026, 12, 31)))
    check("disjoint", False, ranges_overlap(date(2026, 1, 1), date(2026, 2, 1), date(2026, 3, 1), date(2026, 4, 1)))
    check("same_day_boundary", True, ranges_overlap(date(2026, 6, 30), date(2026, 6, 30), date(2026, 6, 30), date(2026, 7, 31)))
    check("zero_length_outside", False, ranges_overlap(date(2026, 1, 1), date(2026, 1, 1), date(2026, 1, 2), date(2026, 2, 1)))
    check("overlap_symmetric", True, ranges_overlap(date(2026, 6, 1), date(2026, 12, 31), date(2026, 1, 1), date(2026, 6, 30)))


def main() -> int:
    renewal_checks()
    mapping_checks()
    overlap_checks()
    failures = RESULTS.count(False)
    if failures:
        print(f"OFFLINE: FAIL ({failures} of {len(RESULTS)} checks)")
        return 1
    print(f"OFFLINE: PASS ({len(RESULTS)} checks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
