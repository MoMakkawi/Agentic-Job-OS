"""Single-user owner authentication for Agentic Job OS API."""

from __future__ import annotations

import hashlib
import hmac
from typing import Iterable, Optional

from fastapi.security import APIKeyHeader, HTTPBearer
from pydantic import BaseModel, ConfigDict

from api.config import APISettings

# Scope constants kept for route declaration clarity under the single-owner model.
SCOPE_READ = "read"
SCOPE_APPROVALS_READ = "approvals:read"
SCOPE_AGENTS_RUN = "agents:run"
SCOPE_WORKFLOWS_RUN = "workflows:run"
SCOPE_EXECUTIONS_WRITE = "executions:write"
SCOPE_SCHEDULES_WRITE = "schedules:write"
SCOPE_APPROVALS_WRITE = "approvals:write"
SCOPE_ADMIN = "admin"
SCOPE_OWNER = "owner"

bearer_scheme = HTTPBearer(auto_error=False, description="Bearer API token (JOBOS_API_TOKEN).")
api_key_scheme = APIKeyHeader(
    name="X-API-Key",
    auto_error=False,
    description="Alternative header for passing the API token.",
)


class Principal(BaseModel):
    """Authenticated single-owner identity attached to requests."""

    model_config = ConfigDict(frozen=True)

    subject: str
    role: str
    scopes: frozenset[str]

    def has_scopes(self, required: Iterable[str]) -> bool:
        if self.role == "owner" or SCOPE_OWNER in self.scopes or SCOPE_ADMIN in self.scopes:
            return True
        return all(scope in self.scopes for scope in required)


OWNER_PRINCIPAL = Principal(
    subject="owner",
    role="owner",
    scopes=frozenset({SCOPE_OWNER, SCOPE_ADMIN}),
)


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class TokenAuthenticator:
    """Verifies tokens against SHA-256 digests using constant-time comparison."""

    def __init__(self, settings: APISettings) -> None:
        self._digests: list[str] = []
        seen: set[str] = set()
        for raw in (
            settings.api_token,
            settings.admin_token,
            settings.operator_token,
            settings.read_token,
        ):
            token = (raw or "").strip()
            if not token:
                continue
            digest = _hash_token(token)
            if digest not in seen:
                seen.add(digest)
                self._digests.append(digest)

    @property
    def is_configured(self) -> bool:
        return bool(self._digests)

    def authenticate(self, raw_token: Optional[str]) -> Optional[Principal]:
        token = (raw_token or "").strip()
        if not token or not self._digests:
            return None
        candidate_digest = _hash_token(token)
        matched = False
        for stored_digest in self._digests:
            if hmac.compare_digest(candidate_digest, stored_digest):
                matched = True
        return OWNER_PRINCIPAL if matched else None
