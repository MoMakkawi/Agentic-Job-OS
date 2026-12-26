"""Domain-agnostic HTTP exception hierarchy for the REST API."""

from __future__ import annotations

from typing import Any, Optional


class APIError(Exception):
    """Base structured error serialized via the standard JSON error envelope."""

    default_status_code: int = 500
    default_code: str = "INTERNAL_SERVER_ERROR"

    def __init__(
        self,
        code: Optional[str] = None,
        message: str = "An unexpected error occurred.",
        *,
        status_code: Optional[int] = None,
        details: Optional[dict[str, Any]] = None,
        headers: Optional[dict[str, str]] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = int(status_code if status_code is not None else self.default_status_code)
        self.code = str(code or self.default_code)
        self.message = str(message)
        self.details = details
        self.headers = dict(headers) if headers else {}


class BadRequestError(APIError):
    default_status_code = 400
    default_code = "BAD_REQUEST"


class UnauthorizedError(APIError):
    default_status_code = 401
    default_code = "UNAUTHORIZED"


class ForbiddenError(APIError):
    default_status_code = 403
    default_code = "FORBIDDEN"


class NotFoundError(APIError):
    default_status_code = 404
    default_code = "NOT_FOUND"


class ConflictError(APIError):
    default_status_code = 409
    default_code = "CONFLICT"


class PayloadTooLargeError(APIError):
    default_status_code = 413
    default_code = "PAYLOAD_TOO_LARGE"


class RateLimitExceededError(APIError):
    default_status_code = 429
    default_code = "RATE_LIMIT_EXCEEDED"


class ServiceUnavailableError(APIError):
    default_status_code = 503
    default_code = "SERVICE_UNAVAILABLE"


class NotImplementedAPIError(APIError):
    default_status_code = 501
    default_code = "NOT_IMPLEMENTED"
