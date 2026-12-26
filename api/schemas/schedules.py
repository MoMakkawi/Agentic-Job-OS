"""Scheduler management schemas."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from api.schemas.common import PaginationMeta


class ScheduleCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    workflow_id: str = Field(min_length=1, max_length=80)
    params: dict[str, Any] = Field(default_factory=dict)
    schedule_type: Literal["interval", "cron"]
    interval_seconds: Optional[int] = Field(default=None, ge=60, le=31_536_000)
    cron_expression: Optional[str] = Field(default=None, min_length=9, max_length=120)
    enabled: bool = True
    allow_overlap: bool = False

    @model_validator(mode="after")
    def _validate_schedule_fields(self) -> "ScheduleCreateRequest":
        if self.schedule_type == "interval":
            if self.interval_seconds is None:
                raise ValueError("interval_seconds is required when schedule_type='interval'.")
            if self.cron_expression is not None:
                raise ValueError("cron_expression must be omitted when schedule_type='interval'.")
        elif self.schedule_type == "cron":
            if not self.cron_expression:
                raise ValueError("cron_expression is required when schedule_type='cron'.")
            if self.interval_seconds is not None:
                raise ValueError("interval_seconds must be omitted when schedule_type='cron'.")
        return self


class ScheduleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    params: Optional[dict[str, Any]] = None
    schedule_type: Optional[Literal["interval", "cron"]] = None
    interval_seconds: Optional[int] = Field(default=None, ge=60, le=31_536_000)
    cron_expression: Optional[str] = Field(default=None, min_length=9, max_length=120)
    enabled: Optional[bool] = None
    allow_overlap: Optional[bool] = None


class ScheduleRecord(BaseModel):
    schedule_id: str
    name: str
    workflow_id: str
    params: dict[str, Any] = Field(default_factory=dict)
    schedule_type: Literal["interval", "cron"]
    interval_seconds: Optional[int] = None
    cron_expression: Optional[str] = None
    enabled: bool
    allow_overlap: bool
    last_run_at: Optional[str] = None
    next_run_at: Optional[str] = None
    created_by: str
    created_at: str
    updated_at: str


class ScheduleListResponse(BaseModel):
    items: list[ScheduleRecord]
    pagination: PaginationMeta


class ScheduleDeleteResponse(BaseModel):
    schedule_id: str
    deleted: bool
