"""Execution lifecycle schemas."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from api.schemas.common import PaginationMeta

ExecutionStateLiteral = Literal[
    "queued",
    "running",
    "completed",
    "failed",
    "cancel_requested",
    "cancelled",
]


class ExecutionRecord(BaseModel):
    execution_id: str
    kind: Literal["agent", "workflow"]
    target_id: str
    status: ExecutionStateLiteral
    params: dict[str, Any] = Field(default_factory=dict)
    result: Optional[dict[str, Any]] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    idempotency_key: Optional[str] = None
    requested_by: str
    approval_id: Optional[str] = None
    schedule_id: Optional[str] = None
    retry_of: Optional[str] = None
    retry_count: int = 0
    has_side_effects: bool = False
    worker_id: Optional[str] = None
    created_at: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    updated_at: str
    progress: Optional[dict[str, Any]] = None


class ExecutionListResponse(BaseModel):
    items: list[ExecutionRecord]
    pagination: PaginationMeta


class ExecutionCancelResponse(BaseModel):
    execution_id: str
    status: ExecutionStateLiteral
    message: str
    stopped: bool


class ExecutionRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_approval: bool = False
    idempotency_key: Optional[str] = Field(default=None, min_length=1, max_length=128)


class ExecutionRetryResponse(BaseModel):
    status: str
    retry_of: str
    execution_id: Optional[str] = None
    approval_id: Optional[str] = None
    status_url: str
    message: str
    created_at: str
