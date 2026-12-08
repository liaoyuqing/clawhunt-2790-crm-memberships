"""Test fixtures: one dedicated PostgreSQL 16 schema per session.

TEST_DATABASE_URL must point at a PostgreSQL 16 database. The suite creates an
isolated schema, installs the overlap trigger there (see crm/ddl.py), and drops
only that schema afterwards; other schemas and data are untouched.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from crm.db import Database
from crm.ddl import install_overlap_guard, mode_label
from crm.main import create_app
from crm.models import Base

SCHEMA = "crm2790_test"
OVERLAP_MODE: str | None = None


def _env_url() -> str:
    """Read the configured URL, treating blank/whitespace-only values as unset."""
    return (os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or "").strip()


HAS_DATABASE = bool(_env_url())


def pytest_configure(config: pytest.Config) -> None:
    """Offline runs skip the coverage gate: only the pure-logic layer is exercised."""
    if not HAS_DATABASE and getattr(config.option, "cov_fail_under", None):
        config.option.cov_fail_under = 0


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Without PostgreSQL only @pytest.mark.offline tests run; the rest skip explicitly."""
    if HAS_DATABASE:
        return
    skip = pytest.mark.skip(reason="requires PostgreSQL (set TEST_DATABASE_URL)")
    for item in items:
        if item.get_closest_marker("offline") is None:
            item.add_marker(skip)


def database_url() -> str:
    url = _env_url()
    if not url:
        pytest.exit(
            "TEST_DATABASE_URL is required: this suite is validated against a real PostgreSQL 16 database",
            returncode=3,
        )
    return url


@pytest.fixture(scope="session")
def admin_engine() -> Iterator[Engine]:
    engine = create_engine(database_url(), isolation_level="AUTOCOMMIT", future=True)
    with engine.connect() as connection:
        connection.execute(text(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE'))
        connection.execute(text(f'CREATE SCHEMA "{SCHEMA}"'))
    yield engine
    with engine.connect() as connection:
        connection.execute(text(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE'))
    engine.dispose()


@pytest.fixture(scope="session")
def engine(admin_engine: Engine) -> Iterator[Engine]:
    engine = create_engine(
        database_url(),
        future=True,
        connect_args={"options": f"-csearch_path={SCHEMA},public"},
    )
    Base.metadata.create_all(engine)
    global OVERLAP_MODE
    with engine.begin() as connection:
        OVERLAP_MODE = install_overlap_guard(connection, SCHEMA)
    print(f"\n[conftest] overlap_guard={mode_label(OVERLAP_MODE)}")
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def overlap_mode() -> str:
    return OVERLAP_MODE or "trigger"


@pytest.fixture(scope="session")
def database(engine: Engine) -> Database:
    return Database(engine)


@pytest.fixture(scope="session")
def app(database: Database):
    return create_app(database=database)


@pytest.fixture()
def client(app) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def clean_memberships(request: pytest.FixtureRequest) -> None:
    if request.node.get_closest_marker("offline") is not None:
        return
    engine: Engine = request.getfixturevalue("engine")
    with engine.begin() as connection:
        connection.execute(text(f'TRUNCATE TABLE "{SCHEMA}".memberships CASCADE'))


@pytest.fixture()
def org_id() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture()
def user_id() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture()
def headers(org_id: uuid.UUID, user_id: uuid.UUID) -> dict[str, str]:
    from tests.helpers import auth_headers

    return auth_headers(org_id, user_id)


@pytest.fixture()
def set_status(engine: Engine):
    def _set_status(membership_id: uuid.UUID, value: str) -> None:
        with engine.begin() as connection:
            connection.execute(
                text(f'UPDATE "{SCHEMA}".memberships SET status = :status WHERE id = :id'),
                {"status": value, "id": membership_id},
            )

    return _set_status


@pytest.fixture()
def count_memberships(engine: Engine):
    def _count(company_id: uuid.UUID | None = None) -> int:
        query = f'SELECT count(*) FROM "{SCHEMA}".memberships'
        params: dict[str, object] = {}
        if company_id is not None:
            query += " WHERE company_id = :company"
            params["company"] = company_id
        with engine.connect() as connection:
            return int(connection.execute(text(query), params).scalar_one())

    return _count