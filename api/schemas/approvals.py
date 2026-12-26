"""Approval management schemas."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from api.schemas.common import PaginationMeta


class ApprovalRecord(BaseModel):
    approval_id: str
    action_type: str
    agent_id: Optional[str] = None
    target_resource: str
    proposed_operation: str
    params: dict[str, Any] = Field(default_factory=dict)
    supporting_info: dict[str, Any] = Field(default_factory=dict)
    status: Literal["pending", "approved", "rejected"]
    requested_by: str
    execution_id: Optional[str] = None
    retry_of: Optional[str] = None
    decided_by: Optional[str] = None
    decision_note: Optional[str] = None
    created_at: str
    decided_at: Optional[str] = None
    updated_at: str


class ApprovalListResponse(BaseModel):
    items: list[ApprovalRecord]
    pagination: PaginationMeta


class ApprovalDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(default="", max_length=1000)


class ApprovalDecisionResponse(BaseModel):
    approval: ApprovalRecord
    execution_id: Optional[str] = None
    status_url: Optional[str] = None
    message: str
