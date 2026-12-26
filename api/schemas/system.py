"""System health, readiness, status, and metrics schemas."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field


class LivenessResponse(BaseModel):
    status: str = "ok"
    service: str = "agentic-job-os-api"
    version: str
    timestamp: str


class ReadinessChecks(BaseModel):
    database: dict[str, Any]
    worker: dict[str, Any]


class ReadinessResponse(BaseModel):
    status: str
    checks: ReadinessChecks
    timestamp: str


class HealthResponse(BaseModel):
    status: str
    liveness: str
    readiness: str
    service: str = "agentic-job-os-api"
    version: str
    checks: ReadinessChecks
    timestamp: str


class SystemStatusResponse(BaseModel):
    service: str = "agentic-job-os-api"
    environment: str
    version: str
    uptime_seconds: float
    database: dict[str, Any]
    worker: dict[str, Any]
    executions: dict[str, int] = Field(default_factory=dict)
    approvals: dict[str, int] = Field(default_factory=dict)
    schedules: dict[str, int] = Field(default_factory=dict)
    pipeline: dict[str, Any] = Field(default_factory=dict)
    agentic: dict[str, Any] = Field(default_factory=dict)
    active_cli_runs: list[dict[str, Any]] = Field(default_factory=list)
    timestamp: str


class SystemMetricsResponse(BaseModel):
    uptime_seconds: float
    http: dict[str, Any]
    executions: dict[str, int]
    approvals: dict[str, int]
    schedules: dict[str, int]
    resources: dict[str, Optional[float | int]]
    timestamp: str


class TechHealthSourceItem(BaseModel):
    source: str
    last_run: str
    fetched: int = 0
    http_summary: str = "200"
    status: str = "OK"


class TechHealthDatabase(BaseModel):
    path: str
    size_mb: float = 0.0
    journal_mode: str = "WAL"
    page_count: int = 0
    lock_status: str = "UNLOCKED"


class TechHealthCVBuild(BaseModel):
    lang: str
    tex_path: str
    pdf_path: str
    pdf_name: str
    sha1: str
    status: str


class TechHealthResponse(BaseModel):
    ok_count: int
    total_count: int = 4
    checks: dict[str, bool] = Field(default_factory=dict)
    sources: list[TechHealthSourceItem] = Field(default_factory=list)
    database: TechHealthDatabase
    providers: dict[str, dict[str, Any]] = Field(default_factory=dict)
    cv_builds: list[TechHealthCVBuild] = Field(default_factory=list)
    timestamp: str


class CVRebuildResponse(BaseModel):
    cv_builds: list[TechHealthCVBuild] = Field(default_factory=list)


class StopAllResponse(BaseModel):
    cancelled_executions: list[str] = Field(default_factory=list)
    stopped_cli_runs: dict[str, Any] = Field(default_factory=dict)
