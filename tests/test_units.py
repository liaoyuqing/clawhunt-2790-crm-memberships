"""Small unit checks for the period arithmetic used by renewal."""

from __future__ import annotations

import uuid

import pytest

from crm.main import create_app, create_app_from_env
from crm.services.membership_service import add_months


@pytest.mark.parametrize(
    ("start", "months", "expected"),
    [
        ("2026-01-01", 12, "2027-01-01"),
        ("2026-01-31", 1, "2026-02-28"),
        ("2024-02-29", 12, "2025-02-28"),
        ("2026-08-31", 1, "2026-09-30"),
        ("2026-12-31", 12, "2027-12-31"),
    ],
)
def test_add_months_clamps_day(start, months, expected):
    from datetime import date

    assert add_months(date.fromisoformat(start), months).isoformat() == expected


def test_create_app_requires_database_url(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    from crm.main import create_app

    with pytest.raises(RuntimeError):
        create_app()


def test_create_app_from_env_reads_database_url(monkeypatch, database):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://example")
    app = create_app_from_env()
    assert app.title == "CRM Memberships API"
    app.state.database.engine.dispose()
