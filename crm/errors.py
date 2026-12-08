"""Domain errors and database-error inspection shared by the API layer.

Every endpoint failure returns {"code": ..., "message": ..., "details": {...}}
so CRM clients can branch on the code field instead of parsing prose.
The helpers below also recognise the two overlap guard shapes (native
EXCLUDE constraint and the equivalent 23P01 trigger), so the API can map both
to one envelope without importing the service module.
"""

from __future__ import annotations

import uuid
from typing import Any

from psycopg import errors as pg_errors

OVERLAP_SQLSTATE = "23P01"
OVERLAP_DETAIL_PREFIX = "conflict_membership_id="


class ApiError(Exception):
    """An error the API renders as the CRM envelope."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}

    def to_payload(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


def membership_not_found(membership_id: Any) -> ApiError:
    return ApiError(
        404,
        "CRM_MEMBERSHIP_NOT_FOUND",
        "membership does not exist in the caller organization",
        {"membership_id": str(membership_id)},
    )


def sqlstate(exc: BaseException) -> str | None:
    """SQLSTATE of a psycopg error, whether wrapped by SQLAlchemy or not."""
    orig = getattr(exc, "orig", exc)
    return getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)


def is_overlap_violation(exc: BaseException) -> bool:
    """True for an EXCLUDE violation and for the trigger's 23P01 raise."""
    orig = getattr(exc, "orig", exc)
    if isinstance(orig, pg_errors.ExclusionViolation):
        return True
    return sqlstate(exc) == OVERLAP_SQLSTATE


def conflict_id_from_error(exc: BaseException) -> str | None:
    """Parse the conflicting membership id from the database DETAIL field."""
    orig = getattr(exc, "orig", exc)
    diag = getattr(orig, "diag", None)
    detail = getattr(diag, "message_detail", None) or ""
    for token in detail.split():
        if not token.startswith(OVERLAP_DETAIL_PREFIX):
            continue
        try:
            return str(uuid.UUID(token[len(OVERLAP_DETAIL_PREFIX) :]))
        except ValueError:
            return None
    return None
