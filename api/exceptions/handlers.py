"""Global FastAPI exception handlers returning consistent JSON envelopes."""

from __future__ import annotations

import logging
import sqlite3
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from api.exceptions.errors import APIError
from api.security.redaction import redact_string
from shared.logging import get_logger

logger = get_logger("api.errors")


def _request_id(request: Request) -> str:
    return str(getattr(request.state, "request_id", None) or "req_unknown")


def build_error_payload(
    *,
    code: str,
    message: str,
    request_id: str,
    details: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {
        "code": code,
        "message": message,
        "request_id": request_id,
    }
    if details is not None:
        error["details"] = details
    return {"error": error}


def _http_status_to_code(status_code: int) -> str:
    mapping = {
        400: "BAD_REQUEST",
        401: "UNAUTHORIZED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        405: "METHOD_NOT_ALLOWED",
        409: "CONFLICT",
        413: "PAYLOAD_TOO_LARGE",
        422: "VALIDATION_ERROR",
        429: "RATE_LIMIT_EXCEEDED",
        501: "NOT_IMPLEMENTED",
        503: "SERVICE_UNAVAILABLE",
    }
    return mapping.get(status_code, "HTTP_ERROR")


def register_exception_handlers(app: FastAPI) -> None:
    """Attach structured JSON handlers without leaking tracebacks or internals."""

    @app.exception_handler(APIError)
    async def _handle_api_error(request: Request, exc: APIError) -> JSONResponse:
        req_id = _request_id(request)
        headers = dict(exc.headers)
        headers["X-Request-ID"] = req_id
        return JSONResponse(
            status_code=exc.status_code,
            content=build_error_payload(
                code=exc.code,
                message=redact_string(exc.message),
                request_id=req_id,
                details=exc.details,
            ),
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        req_id = _request_id(request)
        cleaned_errors = []
        for err in exc.errors():
            loc = ".".join(str(part) for part in err.get("loc", ()) if part != "body")
            cleaned_errors.append(
                {
                    "field": loc or "request",
                    "message": redact_string(str(err.get("msg", "Invalid value"))),
                    "type": str(err.get("type", "value_error")),
                }
            )
        return JSONResponse(
            status_code=422,
            content=build_error_payload(
                code="VALIDATION_ERROR",
                message="Request validation failed.",
                request_id=req_id,
                details={"errors": cleaned_errors},
            ),
            headers={"X-Request-ID": req_id},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        req_id = _request_id(request)
        detail = exc.detail if isinstance(exc.detail, str) else "Request failed."
        headers = dict(getattr(exc, "headers", None) or {})
        headers["X-Request-ID"] = req_id
        return JSONResponse(
            status_code=exc.status_code,
            content=build_error_payload(
                code=_http_status_to_code(exc.status_code),
                message=redact_string(detail),
                request_id=req_id,
            ),
            headers=headers,
        )

    @app.exception_handler(sqlite3.Error)
    async def _handle_sqlite_error(request: Request, exc: sqlite3.Error) -> JSONResponse:
        req_id = _request_id(request)
        logger.log(
            logging.ERROR,
            "Database error on %s %s (request_id=%s): %s",
            request.method,
            request.url.path,
            req_id,
            redact_string(str(exc)),
        )
        return JSONResponse(
            status_code=503,
            content=build_error_payload(
                code="DATABASE_UNAVAILABLE",
                message="The database is temporarily unavailable.",
                request_id=req_id,
            ),
            headers={"X-Request-ID": req_id},
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        req_id = _request_id(request)
        logger.exception(
            "Unhandled error on %s %s (request_id=%s): %s",
            request.method,
            request.url.path,
            req_id,
            redact_string(str(exc)),
        )
        return JSONResponse(
            status_code=500,
            content=build_error_payload(
                code="INTERNAL_SERVER_ERROR",
                message="An internal server error occurred.",
                request_id=req_id,
            ),
            headers={"X-Request-ID": req_id},
        )
