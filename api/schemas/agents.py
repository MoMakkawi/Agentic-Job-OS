"""Agent management schemas."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field


class AgentSummary(BaseModel):
    agent_id: str
    name: str
    description: str
    layer: str
    available: bool
    status: str
    supports_dry_run: bool = False
    requires_approval: bool = False
    approval_note: Optional[str] = None


class AgentDetail(AgentSummary):
    parameters_schema: dict[str, Any] = Field(default_factory=dict)
    config_summary: dict[str, Any] = Field(default_factory=dict)
    unavailable_reason: Optional[str] = None


class AgentListResponse(BaseModel):
    items: list[AgentSummary]
    total: int


class AgentStatusResponse(BaseModel):
    agent_id: str
    available: bool
    status: str
    active_executions: int
    last_execution: Optional[dict[str, Any]] = None
    execution_counts: dict[str, int] = Field(default_factory=dict)
    provider_info: Optional[dict[str, Any]] = None
    unavailable_reason: Optional[str] = None


class AgentRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    params: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: Optional[str] = Field(default=None, min_length=1, max_length=128)


class ExecutionAcceptedResponse(BaseModel):
    status: str
    execution_id: Optional[str] = None
    approval_id: Optional[str] = None
    agent_id: Optional[str] = None
    workflow_id: Optional[str] = None
    status_url: str
    replayed: bool = False
    message: Optional[str] = None
    created_at: str
