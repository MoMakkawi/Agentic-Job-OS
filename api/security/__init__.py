"""API security primitives: authentication, RBAC scopes, and secret redaction."""

from api.security.auth import (
    ROLE_SCOPES,
    SCOPE_ADMIN,
    SCOPE_AGENTS_RUN,
    SCOPE_APPROVALS_READ,
    SCOPE_APPROVALS_WRITE,
    SCOPE_EXECUTIONS_WRITE,
    SCOPE_READ,
    SCOPE_SCHEDULES_WRITE,
    SCOPE_WORKFLOWS_RUN,
    Principal,
    TokenAuthenticator,
    api_key_scheme,
    bearer_scheme,
)
from api.security.redaction import redact_string, redact_value

__all__ = [
    "Principal",
    "ROLE_SCOPES",
    "SCOPE_ADMIN",
    "SCOPE_AGENTS_RUN",
    "SCOPE_APPROVALS_READ",
    "SCOPE_APPROVALS_WRITE",
    "SCOPE_EXECUTIONS_WRITE",
    "SCOPE_READ",
    "SCOPE_SCHEDULES_WRITE",
    "SCOPE_WORKFLOWS_RUN",
    "TokenAuthenticator",
    "api_key_scheme",
    "bearer_scheme",
    "redact_string",
    "redact_value",
]
