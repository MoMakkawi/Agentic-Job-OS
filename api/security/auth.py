"""Token-based authentication and least-privilege scope authorization."""

from __future__ import annotations

import hashlib
import hmac
from typing import Iterable, Optional

from fastapi.security import APIKeyHeader, HTTPBearer
from pydantic import BaseModel, ConfigDict

from api.config import APISettings

SCOPE_READ = "read"
SCOPE_APPROVALS_READ = "approvals:read"
SCOPE_AGENTS_RUN = "agents:run"
SCOPE_WORKFLOWS_RUN = "workflows:run"
SCOPE_EXECUTIONS_WRITE = "executions:write"
SCOPE_SCHEDULES_WRITE = "schedules:write"
SCOPE_APPROVALS_WRITE = "approvals:write"
SCOPE_ADMIN = "admin"

ROLE_SCOPES: dict[str, frozenset[str]] = {
    "reader": frozenset({SCOPE_READ, SCOPE_APPROVALS_READ}),
    "operator": frozenset(
        {
            SCOPE_READ,
            SCOPE_APPROVALS_READ,
            SCOPE_AGENTS_RUN,
            SCOPE_WORKFLOWS_RUN,
            SCOPE_EXECUTIONS_WRITE,
            SCOPE_SCHEDULES_WRITE,
        }
    ),
    "admin": frozenset(
        {
            SCOPE_READ,
            SCOPE_APPROVALS_READ,
            SCOPE_AGENTS_RUN,
            SCOPE_WORKFLOWS_RUN,
            SCOPE_EXECUTIONS_WRITE,
            SCOPE_SCHEDULES_WRITE,
            SCOPE_APPROVALS_WRITE,
            SCOPE_ADMIN,
        }
    ),
}

bearer_scheme = HTTPBearer(auto_error=False, description="Bearer API token (admin, operator, or reader).")
api_key_scheme = APIKeyHeader(
    name="X-API-Key",
    auto_error=False,
    description="Alternative header for passing the API token.",
)


class Principal(BaseModel):
    """Authenticated caller identity attached to protected requests."""

    model_config = ConfigDict(frozen=True)

    subject: str
    role: str
    scopes: frozenset[str]

    def has_scopes(self, required: Iterable[str]) -> bool:
        if SCOPE_ADMIN in self.scopes:
            return True
        return all(scope in self.scopes for scope in required)


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class TokenAuthenticator:
    """Verifies tokens against SHA-256 digests using constant-time comparison."""

    def __init__(self, settings: APISettings) -> None:
        self._entries: list[tuple[str, Principal]] = []
        mapping = (
            ("admin", (settings.admin_token or "").strip()),
            ("operator", (settings.operator_token or "").strip()),
            ("reader", (settings.read_token or "").strip()),
        )
        for role, raw_token in mapping:
            if not raw_token:
                continue
            principal = Principal(
                subject=role,
                role=role,
                scopes=ROLE_SCOPES[role],
            )
            self._entries.append((_hash_token(raw_token), principal))

    @property
    def is_configured(self) -> bool:
        return bool(self._entries)

    def authenticate(self, raw_token: Optional[str]) -> Optional[Principal]:
        token = (raw_token or "").strip()
        if not token or not self._entries:
            return None
        candidate_digest = _hash_token(token)
        matched: Optional[Principal] = None
        for stored_digest, principal in self._entries:
            if hmac.compare_digest(candidate_digest, stored_digest):
                matched = principal
        return matched
