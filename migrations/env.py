"""Alembic environment.

The connection URL comes from the environment (ALEMBIC_DATABASE_URL, then
DATABASE_URL, then TEST_DATABASE_URL). PG_SCHEMA selects the schema migrations
are applied to and defaults to public; the test suite points it at a throwaway
schema.
"""

from __future__ import annotations

import os
import re
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, text

from crm.models import Base

config = context.config
if config.config_file_name is not None:
    try:
        fileConfig(config.config_file_name)
    except Exception:  # pragma: no cover - logging config is optional
        pass

target_metadata = Base.metadata


def _database_url() -> str:
    url = (
        os.environ.get("ALEMBIC_DATABASE_URL")
        or os.environ.get("DATABASE_URL")
        or os.environ.get("TEST_DATABASE_URL")
    )
    if not url:
        raise RuntimeError("DATABASE_URL is not set for the migration environment")
    return url


def _schema() -> str:
    schema = os.environ.get("PG_SCHEMA", "public")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema):
        raise RuntimeError("PG_SCHEMA must be a plain SQL identifier")
    return schema


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        version_table_schema=_schema(),
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    schema = _schema()
    engine = create_engine(_database_url(), future=True)
    try:
        with engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
            connection.execute(text(f'SET search_path TO "{schema}", public'))
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                version_table_schema=schema,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
