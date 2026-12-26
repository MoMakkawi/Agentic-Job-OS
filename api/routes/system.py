"""System health, readiness, status, and metrics routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response

from api.dependencies import AppContainer, get_container, rate_limit, require_scopes
from api.schemas.system import (
    HealthResponse,
    LivenessResponse,
    ReadinessResponse,
    SystemMetricsResponse,
    SystemStatusResponse,
)
from api.security.auth import SCOPE_READ, Principal

router = APIRouter(prefix="/system", tags=["System"])


@router.get(
    "/health/live",
    response_model=LivenessResponse,
    summary="Liveness probe",
    dependencies=[Depends(rate_limit("health"))],
)
def liveness(container: AppContainer = Depends(get_container)) -> dict:
    return container.system_service.liveness()


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    summary="Readiness probe (DB + worker connectivity)",
    dependencies=[Depends(rate_limit("health"))],
)
def readiness(response: Response, container: AppContainer = Depends(get_container)) -> dict:
    ready, payload = container.system_service.readiness()
    if not ready:
        response.status_code = 503
    return payload


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Combined liveness and readiness health check",
    dependencies=[Depends(rate_limit("health"))],
)
def health(response: Response, container: AppContainer = Depends(get_container)) -> dict:
    ready, payload = container.system_service.health()
    if not ready:
        response.status_code = 503
    return payload


@router.get(
    "/status",
    response_model=SystemStatusResponse,
    summary="System, pipeline, and worker status snapshot",
    dependencies=[Depends(rate_limit("system_read"))],
)
def status(
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.system_service.status()


@router.get(
    "/metrics",
    response_model=SystemMetricsResponse,
    summary="HTTP, execution, and host resource metrics",
    dependencies=[Depends(rate_limit("system_read"))],
)
def metrics(
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.system_service.metrics()
