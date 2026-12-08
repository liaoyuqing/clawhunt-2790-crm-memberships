"""Translate database exceptions into the CRM error envelope.

This module is deliberately free of session and connection code: mapping is a
pure function over exception objects, so it can be checked without a database.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import NoResultFound

from crm.errors import (
    ApiError,
    conflict_id_from_error,
    is_overlap_violation,
)

INTERNAL_CODE = "CRM_INTERNAL_ERROR"
INTERNAL_MESSAGE = "internal server error"
RENEWAL_UNIQUE_CONSTRAINT = "uq_membership_renewal_of"


def _constraint_name(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


def map_db_error(exc: BaseException | None) -> tuple[int, str, dict[str, Any]]:
    """Map a data-layer failure to (status, code, details).

    Unknown exceptions never echo their text: SQL fragments and connection
    strings must not reach the client.
    """
    if isinstance(exc, ApiError):
        return (exc.status_code, exc.code, dict(exc.details))
    if exc is None or isinstance(exc, NoResultFound):
        return (404, "CRM_MEMBERSHIP_NOT_FOUND", {})
    if isinstance(exc, PydanticValidationError):
        return (422, "CRM_VALIDATION_ERROR", {"errors": _validation_errors(exc)})
    if is_overlap_violation(exc):
        conflict_id = conflict_id_from_error(exc)
        return (
            409,
            "CRM_MEMBERSHIP_OVERLAP",
            {"conflict_membership_id": conflict_id},
        )
    if isinstance(exc, IntegrityError):
        if _constraint_name(exc) == RENEWAL_UNIQUE_CONSTRAINT:
            return (409, "CRM_MEMBERSHIP_ALREADY_RENEWED", {})
    return (500, INTERNAL_CODE, {})


def _validation_errors(exc: PydanticValidationError) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for error in exc.errors() if hasattr(exc, "errors") else []:
        items.append(
            {
                "type": error.get("type"),
                "loc": list(error.get("loc", ())),
                "msg": error.get("msg"),
            }
        )
    return items
