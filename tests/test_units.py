"""Unit checks for period arithmetic and the overlap-guard selection."""

from __future__ import annotations

import uuid
from datetime import date

import pytest
from psycopg import errors as pg_errors
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from crm import ddl
from crm.main import create_app, create_app_from_env
from crm.services.membership_service import (
    _conflict_id_from_error,
    _overlap_violation,
    add_months,
)


@pytest.mark.parametrize(
    ("start", "months", "expected"),
    [
        ("2026-01-01", 12, "2027-01-01"),
        ("2026-01-31", 1, "2026-02-28"),
        ("2024-02-29", 12, "2025-02-28"),
        ("2028-02-29", 12, "2029-02-28"),
        ("2026-08-31", 1, "2026-09-30"),
        ("2026-12-31", 12, "2027-12-31"),
    ],
)
def test_add_months_clamps_day(start, months, expected):
    assert add_months(date.fromisoformat(start), months).isoformat() == expected


def test_create_app_requires_database_url(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError):
        create_app()


def test_create_app_from_env_reads_database_url(monkeypatch, database):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://example")
    app = create_app_from_env()
    assert app.title == "CRM Memberships API"
    app.state.database.engine.dispose()


class _Result:
    def __init__(self, value):
        self._value = value

    def scalar(self):
        return self._value


class _Savepoint:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.connection.statements.append("RELEASE" if exc is None else "ROLLBACK")
        return False


class _FakeConnection:
    """Just enough of a SQLAlchemy connection for the guard probe."""

    def __init__(self, available: bool, installed: bool = False, create_error: Exception | None = None):
        self.available = available
        self.installed = installed
        self.create_error = create_error
        self.statements: list[str] = []

    def exec_driver_sql(self, sql: str):
        if "pg_available_extensions" in sql:
            return _Result(1 if self.available else 0)
        if "pg_extension" in sql:
            return _Result(1 if self.installed else 0)
        if sql.strip().startswith("CREATE EXTENSION"):
            if self.create_error is not None:
                raise self.create_error
            self.installed = True
            self.statements.append("CREATE EXTENSION")
            return _Result(None)
        self.statements.append(sql)
        return _Result(None)

    def begin_nested(self):
        return _Savepoint(self)


def test_btree_gist_available_reads_catalog():
    assert ddl.btree_gist_available(_FakeConnection(available=True)) is True
    assert ddl.btree_gist_available(_FakeConnection(available=False)) is False


def test_mode_without_btree_gist_uses_trigger():
    connection = _FakeConnection(available=False)
    assert ddl.overlap_guard_mode(connection) == "trigger"
    assert connection.statements == []
    assert ddl.mode_label("trigger") == "trigger(btree_gist unavailable)"


def test_mode_with_btree_gist_uses_exclude():
    connection = _FakeConnection(available=True)
    assert ddl.overlap_guard_mode(connection) == "exclude"
    assert connection.statements == ["CREATE EXTENSION", "RELEASE"]
    assert ddl.mode_label("exclude") == "exclude"


def test_missing_control_file_falls_back_to_trigger():
    connection = _FakeConnection(
        available=True, create_error=SQLAlchemyError("extension is not available")
    )
    assert ddl.overlap_guard_mode(connection) == "trigger"
    assert connection.statements == ["ROLLBACK"]


def test_install_exclude_uses_gist_constraint():
    connection = _FakeConnection(available=True)
    assert ddl.install_overlap_guard(connection) == "exclude"
    ddl_sql = " ".join(connection.statements)
    assert "EXCLUDE USING gist" in ddl_sql
    assert "daterange(start_date, end_date, '[]')" in ddl_sql
    assert "WHERE (deleted_at IS NULL)" in ddl_sql
    assert ddl.GUARD_TRIGGER not in ddl_sql


def test_install_trigger_raises_the_same_sqlstate():
    connection = _FakeConnection(available=False)
    assert ddl.install_overlap_guard(connection, "crm2790_unit") == "trigger"
    ddl_sql = " ".join(connection.statements)
    assert "CREATE OR REPLACE FUNCTION crm2790_unit." + ddl.GUARD_FUNCTION in ddl_sql
    assert "CREATE TRIGGER " + ddl.GUARD_TRIGGER in ddl_sql
    assert "'23P01'" in ddl_sql
    assert "conflict_membership_id=" in ddl_sql


def test_overlap_violation_accepts_both_guard_shapes():
    exclusion = IntegrityError("INSERT", {}, pg_errors.ExclusionViolation("overlap"))
    assert _overlap_violation(exclusion) is True

    raised = pg_errors.RaiseException("membership period overlaps")
    raised.sqlstate = "23P01"
    assert _overlap_violation(IntegrityError("INSERT", {}, raised)) is True

    unique = IntegrityError("INSERT", {}, pg_errors.UniqueViolation("duplicate"))
    assert _overlap_violation(unique) is False


def test_conflict_id_is_read_from_trigger_detail_only():
    from types import SimpleNamespace

    conflict = uuid.uuid4()
    raised = SimpleNamespace(
        sqlstate="23P01",
        diag=SimpleNamespace(message_detail="conflict_membership_id=" + str(conflict)),
    )
    assert _conflict_id_from_error(IntegrityError("INSERT", {}, raised)) == conflict

    exclusion = IntegrityError("INSERT", {}, pg_errors.ExclusionViolation("overlap"))
    assert _conflict_id_from_error(exclusion) is None
