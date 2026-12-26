"""Workflow management routes."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Header, Query, Request, status

from api.dependencies import (
    AppContainer,
    client_ip_from_request,
    get_container,
    rate_limit,
    request_id_from_request,
    require_scopes,
)
from api.schemas.agents import ExecutionAcceptedResponse
from api.schemas.common import PaginationMeta
from api.schemas.executions import ExecutionListResponse
from api.schemas.workflows import WorkflowDetail, WorkflowListResponse, WorkflowRunRequest
from api.security.auth import SCOPE_READ, SCOPE_WORKFLOWS_RUN, Principal

router = APIRouter(prefix="/workflows", tags=["Workflows"])


def _to_summary(spec) -> dict:
    return {
        "workflow_id": spec.workflow_id,
        "name": spec.name,
        "description": spec.description,
        "layer": spec.layer,
        "available": spec.available,
        "supports_scheduling": spec.supports_scheduling,
        "supports_dry_run": spec.supports_dry_run,
        "requires_approval": spec.requires_approval_when is not None,
        "approval_note": spec.approval_note,
        "allow_overlap_default": spec.allow_overlap_default,
    }


@router.get(
    "",
    response_model=WorkflowListResponse,
    summary="List registered workflows",
    dependencies=[Depends(rate_limit("read"))],
)
def list_workflows(
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    items = [_to_summary(s) for s in container.registry.workflows.values()]
    return {"items": items, "total": len(items)}


@router.get(
    "/{workflow_id}",
    response_model=WorkflowDetail,
    summary="Get workflow definition and parameter schema",
    dependencies=[Depends(rate_limit("read"))],
)
def get_workflow(
    workflow_id: str,
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    spec = container.registry.get_workflow(workflow_id)
    return {
        **_to_summary(spec),
        "parameters_schema": spec.params_model.model_json_schema(),
        "steps": list(spec.steps),
    }


@router.get(
    "/{workflow_id}/executions",
    response_model=ExecutionListResponse,
    summary="List execution history for a workflow",
    dependencies=[Depends(rate_limit("read"))],
)
def list_workflow_executions(
    workflow_id: str,
    exec_status: Optional[str] = Query(default=None, alias="status"),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    container.registry.get_workflow(workflow_id)
    items, total = container.execution_service.list_executions(
        kind="workflow",
        target_id=workflow_id,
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


@router.post(
    "/{workflow_id}/run",
    response_model=ExecutionAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue a workflow run (or create an approval request if sensitive)",
    dependencies=[Depends(rate_limit("workflow_run", sensitive=True))],
)
def run_workflow(
    workflow_id: str,
    body: WorkflowRunRequest,
    request: Request,
    idempotency_key_header: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    principal: Principal = Depends(require_scopes(SCOPE_WORKFLOWS_RUN)),
    container: AppContainer = Depends(get_container),
) -> dict:
    idem_key = idempotency_key_header or body.idempotency_key
    return container.execution_service.submit_workflow(
        workflow_id,
        body.params,
        actor=principal.subject,
        idempotency_key=idem_key,
        request_id=request_id_from_request(request),
        client_ip=client_ip_from_request(request),
    )
