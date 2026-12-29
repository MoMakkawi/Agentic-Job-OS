"""Job opportunities schemas (read-only over existing `jobs.db`)."""

from __future__ import annotations

from typing import Any, Literal, Optional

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
    is_new_scrape: bool = False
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


class JobFilterIdsResponse(BaseModel):
    total: int = 0
    with_letter_count: int = 0
    without_letter_count: int = 0
    ids: list[int] = Field(default_factory=list)


class SourceCountItem(BaseModel):
    key: str
    label: str
    count: int


class JobSummaryStatsResponse(BaseModel):
    total_active: int = 0
    new_scrape_count: int = 0
    high_match_count: int = 0
    easy_apply_count: int = 0
    drafted_count: int = 0
    applied_count: int = 0
    shortlisted_count: int = 0
    last_scrape_at: Optional[str] = None
    last_scrape_new: int = 0
    sources: list[SourceCountItem] = Field(default_factory=list)


class JobStatusUpdateRequest(BaseModel):
    status: Literal[
        "NEW",
        "CLEANED",
        "SCORED",
        "SHORTLISTED",
        "DRAFTED",
        "APPLIED",
        "FILTERED_OUT",
        "REJECTED",
    ]


class LetterHeaderSchema(BaseModel):
    full_name: str = ""
    phone: str = ""
    email: str = ""
    location: str = ""
    linkedin: str = ""
    github: str = ""


class LetterRecipientSchema(BaseModel):
    company: str = ""
    team: str = ""
    location: str = ""


class JobLetterResponse(BaseModel):
    exists: bool = False
    filename: str = ""
    file_path: str = ""
    language: str = "en"
    header: LetterHeaderSchema = Field(default_factory=LetterHeaderSchema)
    recipient: LetterRecipientSchema = Field(default_factory=LetterRecipientSchema)
    date_line: str = ""
    subject: str = ""
    paragraphs: list[str] = Field(default_factory=list)
    updated_at: str = ""


class JobLetterUpdateRequest(BaseModel):
    recipient_company: str = ""
    recipient_team: str = ""
    recipient_location: str = ""
    date_line: str = ""
    subject: str = ""
    paragraphs: list[str] = Field(default_factory=list)
    language: Optional[str] = None
