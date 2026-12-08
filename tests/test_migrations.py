"""The Alembic migration really builds the PostgreSQL guards."""

from __future__ import annotations

import os
import uuid
from datetime import date
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from crm.ddl import (
    EXCLUDE_CONSTRAINT,
    GUARD_FUNCTION,
    GUARD_TRIGGER,
    btree_gist_available,
    mode_label,
)
from tests.conftest import database_url

SCHEMA = "crm2790_migration"
REPO_ROOT = Path(__file__).resolve().parents[1]
INSERT_SQL = (
    "INSERT INTO "
    + SCHEMA
    + ".memberships (id, org_id, company_id, tier, start_date, end_date, created_by,"
    " renewal_of_id) VALUES (:id, :org_id, :company_id, 'gold', :start, :end,"
    " :created_by, :renewal_of)"
)


def _insert(connection, company_id, start, end, renewal_of=None) -> uuid.UUID:
    membership_id = uuid.uuid4()
    connection.execute(
        text(INSERT_SQL),
        {
            "id": membership_id,
            "org_id": uuid.uuid4(),
            "company_id": company_id,
            "start": start,
            "end": end,
            "created_by": uuid.uuid4(),
            "renewal_of": renewal_of,
        },
    )
    return membership_id


def test_migration_builds_guards(admin_engine):
    with admin_engine.connect() as connection:
        connection.execute(text(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE'))
        connection.execute(text(f'CREATE SCHEMA "{SCHEMA}"'))

    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    os.environ["PG_SCHEMA"] = SCHEMA
    os.environ["ALEMBIC_DATABASE_URL"] = database_url()
    engine = create_engine(
        database_url(), future=True, connect_args={"options": f"-csearch_path={SCHEMA},public"}
    )
    try:
        command.upgrade(config, "head")

        with engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM " + SCHEMA + ".alembic_version")
            ).scalar_one()
            assert revision == "0001"

            available = btree_gist_available(connection)
            expected_mode = "exclude" if available else "trigger"
            print(f"migration guard mode: {mode_label(expected_mode)}")

            constraint_count = connection.execute(
                text(
                    "SELECT count(*) FROM pg_constraint WHERE conname = :name"
                    " AND conrelid = to_regclass(:table)"
                ),
                {"name": EXCLUDE_CONSTRAINT, "table": SCHEMA + ".memberships"},
            ).scalar_one()
            trigger_names = connection.execute(
                text(
                    "SELECT tgname FROM pg_trigger WHERE tgrelid = to_regclass(:table)"
                    " AND NOT tgisinternal"
                ),
                {"table": SCHEMA + ".memberships"},
            ).scalars().all()
            function_count = connection.execute(
                text(
                    "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
                    " WHERE n.nspname = :schema AND p.proname = :name"
                ),
                {"schema": SCHEMA, "name": GUARD_FUNCTION},
            ).scalar_one()

            if expected_mode == "exclude":
                assert constraint_count == 1
                assert trigger_names == []
                assert function_count == 0
            else:
                assert constraint_count == 0
                assert trigger_names == [GUARD_TRIGGER]
                assert function_count == 1

            unique_index = connection.execute(
                text(
                    "SELECT indexname FROM pg_indexes"
                    " WHERE schemaname = :schema AND indexname = 'uq_membership_renewal_of'"
                ),
                {"schema": SCHEMA},
            ).scalar_one()
            assert unique_index == "uq_membership_renewal_of"

        company_id = uuid.uuid4()
        with engine.begin() as connection:
            _insert(connection, company_id, date(2026, 1, 1), date(2026, 12, 31))

        with engine.connect() as connection:
            with pytest.raises(IntegrityError) as overlap:
                _insert(connection, company_id, date(2026, 6, 1), date(2027, 5, 31))
                connection.commit()
            connection.rollback()
        assert overlap.value.orig.sqlstate == "23P01"
        if expected_mode == "trigger":
            assert "conflict_membership_id=" in (overlap.value.orig.diag.message_detail or "")
        else:
            assert overlap.value.orig.diag.constraint_name == EXCLUDE_CONSTRAINT

        parent_id = uuid.uuid4()
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO "
                    + SCHEMA
                    + ".memberships (id, org_id, company_id, tier, start_date, end_date,"
                    " created_by) VALUES (:id, :org_id, :company_id, 'gold', :start, :end,"
                    " :created_by)"
                ),
                {
                    "id": parent_id,
                    "org_id": uuid.uuid4(),
                    "company_id": uuid.uuid4(),
                    "start": date(2026, 1, 1),
                    "end": date(2026, 12, 31),
                    "created_by": uuid.uuid4(),
                },
            )

        with engine.connect() as connection:
            with pytest.raises(IntegrityError) as renewed:
                _insert(
                    connection, uuid.uuid4(), date(2027, 1, 1), date(2027, 12, 31),
                    renewal_of=parent_id,
                )
                _insert(
                    connection, uuid.uuid4(), date(2028, 1, 1), date(2028, 12, 31),
                    renewal_of=parent_id,
                )
                connection.commit()
            connection.rollback()
        assert renewed.value.orig.diag.constraint_name == "uq_membership_renewal_of"
    finally:
        os.environ.pop("PG_SCHEMA", None)
        os.environ.pop("ALEMBIC_DATABASE_URL", None)
        engine.dispose()
        with admin_engine.connect() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE'))
