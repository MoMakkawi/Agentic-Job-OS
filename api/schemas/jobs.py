"""Job opportunities schemas (read-only over existing `jobs.db`)."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field

from api.schemas.common import PaginationMeta


class JobCleaningSchema(BaseModel):
    decision: str = ""
    category: str = ""
    reason: str = ""
    work_mode: str = ""
    language_summary: str = ""
    min_years: Optional[int] = None
    max_years: Optional[int] = None
    cleaned_at: str = ""


class JobEvaluationSchema(BaseModel):
    stage: str = ""
    pre_score: Optional[int] = None
    final_score: Optional[int] = None
    tier: str = ""
    recommendation: str = ""
    confidence: Optional[float] = None
    subscores: dict[str, Any] = Field(default_factory=dict)
    strengths: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    missing_keywords: list[str] = Field(default_factory=list)
    caps: list[Any] = Field(default_factory=list)
    model: str = ""
    evaluated_at: str = ""


class JobArtifactSchema(BaseModel):
    id: int
    artifact_type: str
    file_path: str
    language: str = ""
    provider: str = ""
    model: str = ""
    word_count: int = 0
    estimated_pages: int = 1
    revisions: int = 0
    grounding_warnings: list[str] = Field(default_factory=list)
    created_at: str = ""


class JobSummary(BaseModel):
    id: int
    job_id: str
    source: str
    title: str
    company: str
    location: str
    contract_type: str
    posted_date: str
    url: str
    language: str
    status: str
    match_score: Optional[int] = None
    tier: Optional[str] = None
    recommendation: Optional[str] = None
    work_mode: Optional[str] = None
    easy_apply: str = ""
    years_required: str = ""
    has_letter: bool = False
    fetched_at: str
    last_seen_at: str = ""
    updated_at: str = ""


class JobDetail(JobSummary):
    description: str = ""
    match_reason: str = ""
    letter_path: str = ""
    required_languages: str = ""
    language_levels: str = ""
    times_seen: int = 1
    evaluated_at: str = ""
    duplicate_of: str = ""
    cleaning: Optional[JobCleaningSchema] = None
    evaluation: Optional[JobEvaluationSchema] = None
    artifacts: list[JobArtifactSchema] = Field(default_factory=list)


class JobListResponse(BaseModel):
    items: list[JobSummary]
    pagination: PaginationMeta
