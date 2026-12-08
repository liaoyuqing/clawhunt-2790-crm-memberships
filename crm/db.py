"""Database wiring: one engine per application, one session per request."""

from __future__ import annotations

import os
from collections.abc import Iterator

from fastapi import Request
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. Point it at a PostgreSQL 16 database; "
            "this service relies on PostgreSQL-only guards (overlap trigger)."
        )
    return url


class Database:
    """Owns the engine and the session factory used by request dependencies."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.session_factory = sessionmaker(
            bind=engine,
            autoflush=False,
            expire_on_commit=False,
            future=True,
        )

    @classmethod
    def from_url(cls, url: str) -> "Database":
        return cls(create_engine(url, pool_pre_ping=True, future=True))


def get_session(request: Request) -> Iterator[Session]:
    database: Database = request.app.state.database
    session = database.session_factory()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
