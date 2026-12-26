"""Approval management routes for sensitive operations."""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request

from api.dependencies import (
    AppContainer,
    client_ip_from_request,
    get_container,
    rate_limit,
    request_id_from_request,
    require_scopes,
)
from api.schemas.approvals import (
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    ApprovalListResponse,
    ApprovalRecord,
)
from api.schemas.common import PaginationMeta
from api.security.auth import SCOPE_APPROVALS_READ, SCOPE_APPROVALS_WRITE, Principal

router = APIRouter(prefix="/approvals", tags=["Approvals"])


@router.get(
    "",
    response_model=ApprovalListResponse,
    summary="List approval requests",
    dependencies=[Depends(rate_limit("read"))],
)
def list_approvals(
    status: Optional[Literal["pending", "approved", "rejected"]] = Query(default=None),
    action_type: Optional[str] = Query(default=None),
    agent_id: Optional[str] = Query(default=None),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scopes(SCOPE_APPROVALS_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    items, total = container.approval_service.list_approvals(
        status=status,
        action_type=action_type,
        agent_id=agent_id,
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
    "/{approval_id}",
    response_model=ApprovalRecord,
    summary="Get a single approval request",
    dependencies=[Depends(rate_limit("read"))],
)
def get_approval(
    approval_id: str,
    _principal: Principal = Depends(require_scopes(SCOPE_APPROVALS_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.approval_service.get_approval(approval_id)


@router.post(
    "/{approval_id}/approve",
    response_model=ApprovalDecisionResponse,
    summary="Approve a pending sensitive action (admin scope required)",
    dependencies=[Depends(rate_limit("approval_decision", sensitive=True))],
)
def approve_request(
    approval_id: str,
    body: ApprovalDecisionRequest,
    request: Request,
    principal: Principal = Depends(require_scopes(SCOPE_APPROVALS_WRITE)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.approval_service.approve(
        approval_id,
        actor=principal.subject,
        note=body.note,
        request_id=request_id_from_request(request),
        client_ip=client_ip_from_request(request),
    )


@router.post(
    "/{approval_id}/reject",
    response_model=ApprovalDecisionResponse,
    summary="Reject a pending sensitive action (admin scope required)",
    dependencies=[Depends(rate_limit("approval_decision", sensitive=True))],
)
def reject_request(
    approval_id: str,
    body: ApprovalDecisionRequest,
    request: Request,
    principal: Principal = Depends(require_scopes(SCOPE_APPROVALS_WRITE)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.approval_service.reject(
        approval_id,
        actor=principal.subject,
        note=body.note,
        request_id=request_id_from_request(request),
        client_ip=client_ip_from_request(request),
    )
