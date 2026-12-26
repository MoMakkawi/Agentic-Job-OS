"""Execution management routes."""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status

from api.dependencies import (
    AppContainer,
    client_ip_from_request,
    get_container,
    rate_limit,
    request_id_from_request,
    require_scopes,
)
from api.schemas.common import PaginationMeta
from api.schemas.executions import (
    ExecutionCancelResponse,
    ExecutionListResponse,
    ExecutionRecord,
    ExecutionRetryRequest,
    ExecutionRetryResponse,
)
from api.schemas.logs import LogListResponse
from api.security.auth import SCOPE_EXECUTIONS_WRITE, SCOPE_READ, Principal

router = APIRouter(prefix="/executions", tags=["Executions"])


@router.get(
    "",
    response_model=ExecutionListResponse,
    summary="List executions with optional filters",
    dependencies=[Depends(rate_limit("read"))],
)
def list_executions(
    kind: Optional[Literal["agent", "workflow"]] = Query(default=None),
    target_id: Optional[str] = Query(default=None),
    exec_status: Optional[str] = Query(default=None, alias="status"),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    items, total = container.execution_service.list_executions(
        kind=kind,
        target_id=target_id,
        status=exec_status,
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
    "/{execution_id}",
    response_model=ExecutionRecord,
    summary="Get execution status and results",
    dependencies=[Depends(rate_limit("read"))],
)
def get_execution(
    execution_id: str,
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.execution_service.get_execution(execution_id)


@router.get(
    "/{execution_id}/logs",
    response_model=LogListResponse,
    summary="Get redacted logs for a specific execution",
    dependencies=[Depends(rate_limit("read"))],
)
def get_execution_logs(
    execution_id: str,
    severity: Optional[str] = Query(default=None),
    since: Optional[str] = Query(default=None),
    until: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    # Ensure execution exists (404 otherwise)
    container.execution_service.get_execution(execution_id)
    items, total = container.log_service.list_logs(
        source="execution",
        execution_id=execution_id,
        severity=severity,
        since=since,
        until=until,
        limit=limit,
        offset=offset,
    )
    return {
        "items": items,
        "pagination": PaginationMeta(
            total=total, limit=limit, offset=offset, has_more=(offset + len(items)) < total
        ),
    }


@router.post(
    "/{execution_id}/cancel",
    response_model=ExecutionCancelResponse,
    summary="Cooperatively cancel a queued or running execution",
    dependencies=[Depends(rate_limit("execution_write", sensitive=True))],
)
def cancel_execution(
    execution_id: str,
    request: Request,
    response: Response,
    principal: Principal = Depends(require_scopes(SCOPE_EXECUTIONS_WRITE)),
    container: AppContainer = Depends(get_container),
) -> dict:
    payload, http_status, _msg = container.execution_service.cancel_execution(
        execution_id,
        actor=principal.subject,
        request_id=request_id_from_request(request),
        client_ip=client_ip_from_request(request),
    )
    response.status_code = http_status
    return payload


@router.post(
    "/{execution_id}/retry",
    response_model=ExecutionRetryResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry a failed or cancelled execution (guards side-effecting actions)",
    dependencies=[Depends(rate_limit("execution_write", sensitive=True))],
)
def retry_execution(
    execution_id: str,
    body: ExecutionRetryRequest,
    request: Request,
    idempotency_key_header: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    principal: Principal = Depends(require_scopes(SCOPE_EXECUTIONS_WRITE)),
    container: AppContainer = Depends(get_container),
) -> dict:
    idem_key = idempotency_key_header or body.idempotency_key
    return container.execution_service.retry_execution(
        execution_id,
        actor=principal.subject,
        request_approval=body.request_approval,
        idempotency_key=idem_key,
        request_id=request_id_from_request(request),
        client_ip=client_ip_from_request(request),
    )
