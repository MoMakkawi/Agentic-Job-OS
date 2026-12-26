"""Schedule management routes backed by SQLite leader-elected scheduler."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query, Request, status

from api.dependencies import (
    AppContainer,
    client_ip_from_request,
    get_container,
    rate_limit,
    request_id_from_request,
    require_scopes,
)
from api.schemas.common import PaginationMeta
from api.schemas.schedules import (
    ScheduleCreateRequest,
    ScheduleDeleteResponse,
    ScheduleListResponse,
    ScheduleRecord,
    ScheduleUpdateRequest,
)
from api.security.auth import SCOPE_READ, SCOPE_SCHEDULES_WRITE, Principal

router = APIRouter(prefix="/schedules", tags=["Schedules"])


@router.get(
    "",
    response_model=ScheduleListResponse,
    summary="List configured workflow schedules",
    dependencies=[Depends(rate_limit("read"))],
)
def list_schedules(
    enabled: Optional[bool] = Query(default=None),
    workflow_id: Optional[str] = Query(default=None),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    items, total = container.schedule_service.list_schedules(
        enabled=enabled,
        workflow_id=workflow_id,
        limit=limit,
        offset=offset,
    )
    return {
        "items": items,
        "pagination": PaginationMeta(
            total=total, limit=limit, offset=offset, has_more=(offset + len(items)) < total
        ),
    }


@router.get(
    "/{schedule_id}",
    response_model=ScheduleRecord,
    summary="Get a single workflow schedule",
    dependencies=[Depends(rate_limit("read"))],
)
def get_schedule(
    schedule_id: str,
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.schedule_service.get_schedule(schedule_id)


@router.post(
    "",
    response_model=ScheduleRecord,
    status_code=status.HTTP_201_CREATED,
    summary="Create a workflow schedule (interval or 5-field cron)",
    dependencies=[Depends(rate_limit("schedule_write", sensitive=True))],
)
def create_schedule(
    body: ScheduleCreateRequest,
    request: Request,
    principal: Principal = Depends(require_scopes(SCOPE_SCHEDULES_WRITE)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.schedule_service.create_schedule(
        name=body.name,
        workflow_id=body.workflow_id,
        params=body.params,
        schedule_type=body.schedule_type,
        interval_seconds=body.interval_seconds,
        cron_expression=body.cron_expression,
        enabled=body.enabled,
        allow_overlap=body.allow_overlap,
        actor=principal.subject,
        request_id=request_id_from_request(request),
        client_ip=client_ip_from_request(request),
    )


@router.patch(
    "/{schedule_id}",
    response_model=ScheduleRecord,
    summary="Update a workflow schedule",
    dependencies=[Depends(rate_limit("schedule_write", sensitive=True))],
)
def update_schedule(
    schedule_id: str,
    body: ScheduleUpdateRequest,
    request: Request,
    principal: Principal = Depends(require_scopes(SCOPE_SCHEDULES_WRITE)),
    container: AppContainer = Depends(get_container),
) -> dict:
    updates = body.model_dump(exclude_unset=True)
    return container.schedule_service.update_schedule(
        schedule_id,
        updates,
        actor=principal.subject,
        request_id=request_id_from_request(request),
        client_ip=client_ip_from_request(request),
    )


@router.delete(
    "/{schedule_id}",
    response_model=ScheduleDeleteResponse,
    summary="Delete a workflow schedule",
    dependencies=[Depends(rate_limit("schedule_write", sensitive=True))],
)
def delete_schedule(
    schedule_id: str,
    request: Request,
    principal: Principal = Depends(require_scopes(SCOPE_SCHEDULES_WRITE)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.schedule_service.delete_schedule(
        schedule_id,
        actor=principal.subject,
        request_id=request_id_from_request(request),
        client_ip=client_ip_from_request(request),
    )
