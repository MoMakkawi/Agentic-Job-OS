"""Read-only application pipeline schemas (no auto-apply endpoints)."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from api.schemas.common import PaginationMeta


class ApplicationSummary(BaseModel):
    application_id: str
    kind: Literal["job", "outreach_draft"]
    status: str
    company: str
    role_title: str
    source: str
    source_url: str
    language: str = ""
    match_score: Optional[int] = None
    tier: Optional[str] = None
    artifact_count: int = 0
    letter_path: Optional[str] = None
    draft_ref: Optional[str] = None
    updated_at: str = ""


class ApplicationDetail(ApplicationSummary):
    location: str = ""
    contract_type: str = ""
    match_reason: str = ""
    recipient_email: Optional[str] = None
    subject: Optional[str] = None
    hook: Optional[str] = None
    provider: Optional[str] = None
    account_alias: Optional[str] = None
    word_count: Optional[int] = None
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    note: str = "Human-in-the-loop only: automated job submission is disabled."


class ApplicationListResponse(BaseModel):
    items: list[ApplicationSummary]
    pagination: PaginationMeta
