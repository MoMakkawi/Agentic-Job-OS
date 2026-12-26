"""Agent management routes."""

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
from api.schemas.agents import (
    AgentDetail,
    AgentListResponse,
    AgentRunRequest,
    AgentStatusResponse,
    AgentSummary,
    ExecutionAcceptedResponse,
)
from api.schemas.common import PaginationMeta
from api.schemas.executions import ExecutionListResponse
from api.security.auth import SCOPE_AGENTS_RUN, SCOPE_READ, Principal
from api.worker.state_machine import ACTIVE_STATES

router = APIRouter(prefix="/agents", tags=["Agents"])


def _to_summary(spec) -> dict:
    return {
        "agent_id": spec.agent_id,
        "name": spec.name,
        "description": spec.description,
        "layer": spec.layer,
        "available": spec.available,
        "status": "available" if spec.available else "unavailable",
        "supports_dry_run": spec.supports_dry_run,
        "requires_approval": spec.requires_approval_when is not None,
        "approval_note": spec.approval_note,
    }


@router.get(
    "",
    response_model=AgentListResponse,
    summary="List registered agents",
    dependencies=[Depends(rate_limit("read"))],
)
def list_agents(
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    items = [_to_summary(s) for s in container.registry.agents.values()]
    return {"items": items, "total": len(items)}


@router.get(
    "/{agent_id}",
    response_model=AgentDetail,
    summary="Get agent definition and parameter schema",
    dependencies=[Depends(rate_limit("read"))],
)
def get_agent(
    agent_id: str,
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    spec = container.registry.get_agent(agent_id)
    return {
        **_to_summary(spec),
        "parameters_schema": spec.params_model.model_json_schema(),
        "config_summary": spec.config_summary(container.app_config),
        "unavailable_reason": spec.unavailable_reason,
    }


@router.get(
    "/{agent_id}/status",
    response_model=AgentStatusResponse,
    summary="Get agent availability and execution status",
    dependencies=[Depends(rate_limit("read"))],
)
def get_agent_status(
    agent_id: str,
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    spec = container.registry.get_agent(agent_id)
    recent, _ = container.store.list_executions(kind="agent", target_id=agent_id, limit=100, offset=0)
    counts: dict[str, int] = {}
    active = 0
    active_vals = {s.value for s in ACTIVE_STATES}
    for rec in recent:
        st = rec["status"]
        counts[st] = counts.get(st, 0) + 1
        if st in active_vals:
            active += 1
    return {
        "agent_id": spec.agent_id,
        "available": spec.available,
        "status": "running" if active > 0 else ("available" if spec.available else "unavailable"),
        "active_executions": active,
        "last_execution": recent[0] if recent else None,
        "execution_counts": counts,
        "provider_info": spec.config_summary(container.app_config) or None,
        "unavailable_reason": spec.unavailable_reason,
    }


@router.get(
    "/{agent_id}/executions",
    response_model=ExecutionListResponse,
    summary="List execution history for an agent",
    dependencies=[Depends(rate_limit("read"))],
)
def list_agent_executions(
    agent_id: str,
    exec_status: Optional[str] = Query(default=None, alias="status"),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    container.registry.get_agent(agent_id)
    items, total = container.execution_service.list_executions(
        kind="agent",
        target_id=agent_id,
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
    "/{agent_id}/run",
    response_model=ExecutionAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue an agent run (or create an approval request if sensitive)",
    dependencies=[Depends(rate_limit("agent_run", sensitive=True))],
)
def run_agent(
    agent_id: str,
    body: AgentRunRequest,
    request: Request,
    idempotency_key_header: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    principal: Principal = Depends(require_scopes(SCOPE_AGENTS_RUN)),
    container: AppContainer = Depends(get_container),
) -> dict:
    idem_key = idempotency_key_header or body.idempotency_key
    return container.execution_service.submit_agent(
        agent_id,
        body.params,
        actor=principal.subject,
        idempotency_key=idem_key,
        request_id=request_id_from_request(request),
        client_ip=client_ip_from_request(request),
    )
