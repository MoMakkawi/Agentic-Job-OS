"""Logging and audit monitoring schemas."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from api.schemas.common import PaginationMeta


class LogEntry(BaseModel):
    id: str
    source: Literal["execution", "audit", "pipeline"]
    execution_id: Optional[str] = None
    ts: str
    level: str
    layer: str
    message: str
    data: dict[str, Any] = Field(default_factory=dict)


class LogListResponse(BaseModel):
    items: list[LogEntry]
    pagination: PaginationMeta


class LogStatsResponse(BaseModel):
    total_24h: int = 0
    errors_warnings: int = 0
    active_swarm_runs: int = 0
    success_rate: float = 100.0
    sources: list[str] = Field(default_factory=list)
