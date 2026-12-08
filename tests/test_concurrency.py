"""Concurrency: the database guards decide, not application pre-checks."""

from __future__ import annotations

import threading
import uuid
from datetime import date

from crm.errors import ApiError
from crm.iam import Principal
from crm.schemas import MembershipCreate, MembershipRenew
from crm.services import membership_service as service


def _principal(org_id: uuid.UUID) -> Principal:
    return Principal(
        user_id=uuid.uuid4(),
        org_id=org_id,
        site_id=None,
        permissions=frozenset({"crm.membership.read", "crm.membership.write"}),
    )


def _run_workers(target, count: int = 2) -> list:
    barrier = threading.Barrier(count)
    outcomes: list = []
    lock = threading.Lock()

    def wrapper() -> None:
        try:
            barrier.wait(timeout=10)
            outcome = target()
        except ApiError as exc:
            outcome = (exc.code, exc.status_code)
        except Exception as exc:  # pragma: no cover - surfaced through assertion
            outcome = ("unexpected_error", repr(exc))
        with lock:
            outcomes.append(outcome)

    threads = [threading.Thread(target=wrapper) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return outcomes


def test_concurrent_renew_allows_exactly_one_live_renewal(database):
    principal = _principal(uuid.uuid4())
    company_id = uuid.uuid4()
    with database.session_factory() as session:
        original = service.create_membership(
            session,
            principal,
            MembershipCreate(
                company_id=company_id,
                tier="gold",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 12, 31),
            ),
        )
        original_id = original.id

    def renew_once():
        with database.session_factory() as session:
            renewal = service.renew_membership(
                session, principal, original_id, MembershipRenew()
            )
            return ("created", str(renewal.id))

    outcomes = _run_workers(renew_once)
    codes = sorted(outcome[0] for outcome in outcomes)
    assert codes == ["CRM_MEMBERSHIP_ALREADY_RENEWED", "created"]


def test_concurrent_overlapping_create_allows_one_row(database, count_memberships):
    principal = _principal(uuid.uuid4())
    company_id = uuid.uuid4()
    start, end = date(2026, 1, 1), date(2026, 12, 31)

    def create_once():
        with database.session_factory() as session:
            row = service.create_membership(
                session,
                principal,
                MembershipCreate(
                    company_id=company_id, tier="gold", start_date=start, end_date=end
                ),
            )
            return ("created", str(row.id))

    outcomes = _run_workers(create_once)
    codes = sorted(outcome[0] for outcome in outcomes)
    assert codes == ["CRM_MEMBERSHIP_OVERLAP", "created"]
    assert count_memberships(company_id) == 1
