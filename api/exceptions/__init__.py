"""Structured API exception types and FastAPI error handlers."""

from api.exceptions.errors import (
    APIError,
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    NotImplementedAPIError,
    PayloadTooLargeError,
    RateLimitExceededError,
    ServiceUnavailableError,
    UnauthorizedError,
)
from api.exceptions.handlers import register_exception_handlers

__all__ = [
    "APIError",
    "BadRequestError",
    "ConflictError",
    "ForbiddenError",
    "NotFoundError",
    "NotImplementedAPIError",
    "PayloadTooLargeError",
    "RateLimitExceededError",
    "ServiceUnavailableError",
    "UnauthorizedError",
    "register_exception_handlers",
]
