"""FastAPI application factory."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from crm.api import memberships
from crm.db import Database, database_url, get_session
from crm.errors import ApiError
from crm.schemas import HealthOut


def _validation_errors(exc: RequestValidationError) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for error in exc.errors():
        items.append(
            {
                "type": error.get("type"),
                "loc": list(error.get("loc", ())),
                "msg": error.get("msg"),
            }
        )
    return items


def create_app(database: Database | None = None) -> FastAPI:
    application = FastAPI(
        title="CRM Memberships API",
        version="1.0.0",
        description="Membership CRUD and one-click renewal for the membership-space CRM.",
    )
    application.state.database = database or Database.from_url(database_url())

    @application.exception_handler(ApiError)
    async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_payload())

    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = _validation_errors(exc)
        touched_status = request.method == "PATCH" and any(
            len(item["loc"]) >= 2 and item["loc"][0] == "body" and item["loc"][-1] == "status"
            for item in errors
        )
        if touched_status:
            return JSONResponse(
                status_code=422,
                content={
                    "code": "CRM_MEMBERSHIP_STATUS_IMMUTABLE",
                    "message": (
                        "status is owned by the membership status-flow ticket; "
                        "it cannot be changed through PATCH"
                    ),
                    "details": {"errors": errors},
                },
            )
        return JSONResponse(
            status_code=422,
            content={
                "code": "CRM_VALIDATION_ERROR",
                "message": "request validation failed",
                "details": {"errors": errors},
            },
        )

    @application.get("/healthz", response_model=HealthOut, tags=["ops"])
    def healthz(session: Session = Depends(get_session)) -> HealthOut:
        session.execute(text("SELECT 1"))
        return HealthOut(status="ok", database="postgresql")

    application.include_router(memberships.router)
    return application


def create_app_from_env() -> FastAPI:
    """Entry point for uvicorn's factory mode."""
    return create_app()
