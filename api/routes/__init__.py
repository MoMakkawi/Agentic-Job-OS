"""Versioned API router aggregation (`/api/v1`)."""

from __future__ import annotations

from fastapi import APIRouter

from api.routes import (
    agents,
    applications,
    approvals,
    config_mgmt,
    executions,
    jobs,
    logs,
    outreach,
    schedules,
    system,
    workflows,
)

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(system.router)
api_v1_router.include_router(agents.router)
api_v1_router.include_router(workflows.router)
api_v1_router.include_router(executions.router)
api_v1_router.include_router(jobs.router)
api_v1_router.include_router(applications.router)
api_v1_router.include_router(approvals.router)
api_v1_router.include_router(schedules.router)
api_v1_router.include_router(logs.router)
api_v1_router.include_router(outreach.router)
api_v1_router.include_router(config_mgmt.router)

__all__ = ["api_v1_router"]
