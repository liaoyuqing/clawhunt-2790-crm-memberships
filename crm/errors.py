"""Domain errors rendered through one CRM error envelope.

Every endpoint failure returns {"code": ..., "message": ..., "details": {...}}
so CRM clients can branch on the code field instead of parsing prose.
"""

from __future__ import annotations

from typing import Any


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
