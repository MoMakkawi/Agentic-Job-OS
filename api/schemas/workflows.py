"""Workflow management and per-workflow validated parameter schemas."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class EmptyParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScrapeParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal[
        "all",
        "boards",
        "hellowork",
        "glassdoor",
        "ats_boards",
        "jobteaser",
        "welcometothejungle",
        "startupmap",
        "stationf",
        "companies",
    ] = "all"
    companies: list[str] = Field(default_factory=list, max_length=50)
    dry_run: bool = False
    skip_score: bool = True
    resume: bool = False
    fresh: bool = False
    ignore_cache: bool = False
    max_pages: Optional[int] = Field(default=None, ge=1, le=500)
    max_jobs: Optional[int] = Field(default=None, ge=1, le=10000)
    keyword: Optional[str] = Field(default=None, max_length=120)
    workers: Optional[int] = Field(default=None, ge=1, le=16)
    sequential: bool = False
    offline_wait_sec: Optional[float] = Field(default=None, ge=0.0, le=3600.0)
    reset_db: bool = False

    @field_validator("companies")
    @classmethod
    def _clean_companies(cls, vals: list[str]) -> list[str]:
        return [v.strip().lower() for v in vals if v and v.strip()]


class CleanParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dry_run: bool = False
    force: bool = False


class CleanRestoreParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Optional[str] = Field(default=None, max_length=120)


class ProfileInitParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cv_path: Optional[str] = Field(default=None, max_length=300)
    use_llm: bool = False
    llm_model: Optional[str] = Field(default=None, max_length=120)


class ScoreParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force: bool = False
    verbose: bool = False


class MotivationLetterParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_identifier: Optional[str] = Field(default=None, max_length=300)
    status: str = Field(default="SHORTLISTED", max_length=40)
    tier: Optional[str] = Field(default=None, max_length=20)
    min_score: Optional[int] = Field(default=None, ge=0, le=100)
    limit: Optional[int] = Field(default=5, ge=1, le=50)
    force: bool = False
    provider: Optional[Literal["ragarenn", "ollama", "openai", "gemini", "anthropic"]] = None
    model: Optional[str] = Field(default=None, max_length=120)
    workers: Optional[int] = Field(default=None, ge=1, le=8)
    fallback_mode: Optional[Literal["notify_only", "auto", "none"]] = None
    lang: Optional[Literal["en", "fr"]] = None
    critic_enabled: Optional[bool] = None
    update_status: bool = True
    dry_run: bool = False


class SwarmOutreachParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dry_run: bool = True
    limit: Optional[int] = Field(default=None, ge=1, le=50)
    provider: Optional[Literal["graph", "eml", "imap"]] = None
    account: Optional[str] = Field(default=None, max_length=64)
    lookback_days: Optional[int] = Field(default=None, ge=0, le=365)
    from_json: Optional[str] = Field(default=None, max_length=300)
    attach_cv: Optional[bool] = None
    attach_motivation_letter: Optional[bool] = None


class TrackExportParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filename: Optional[str] = Field(default=None, max_length=120)


class RefreshPipelineParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal[
        "all",
        "boards",
        "hellowork",
        "glassdoor",
        "ats_boards",
        "jobteaser",
        "welcometothejungle",
        "startupmap",
        "stationf",
        "companies",
    ] = "all"
    companies: list[str] = Field(default_factory=list, max_length=50)
    max_pages: Optional[int] = Field(default=None, ge=1, le=500)
    max_jobs: Optional[int] = Field(default=None, ge=1, le=10000)
    force_clean: bool = False
    force_score: bool = False


class WorkflowSummary(BaseModel):
    workflow_id: str
    name: str
    description: str
    layer: str
    available: bool
    supports_scheduling: bool = True
    supports_dry_run: bool = False
    requires_approval: bool = False
    approval_note: Optional[str] = None
    allow_overlap_default: bool = False


class WorkflowDetail(WorkflowSummary):
    parameters_schema: dict[str, Any] = Field(default_factory=dict)
    steps: list[str] = Field(default_factory=list)


class WorkflowListResponse(BaseModel):
    items: list[WorkflowSummary]
    total: int


class WorkflowRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    params: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: Optional[str] = Field(default=None, min_length=1, max_length=128)
