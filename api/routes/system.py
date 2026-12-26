"""System health, readiness, status, and metrics routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import FileResponse

from api.dependencies import AppContainer, get_container, rate_limit, require_scopes
from api.schemas.system import (
    CVRebuildResponse,
    HealthResponse,
    LivenessResponse,
    ReadinessResponse,
    StopAllResponse,
    SystemMetricsResponse,
    SystemStatusResponse,
    TechHealthResponse,
)
from api.security.auth import SCOPE_EXECUTIONS_WRITE, SCOPE_READ, Principal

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


@router.get(
    "/tech-health",
    response_model=TechHealthResponse,
    summary="Detailed Tech Health check for Sources, SQLite WAL, LLM/Graph providers, and CV PDFs",
    dependencies=[Depends(rate_limit("system_read"))],
)
def tech_health(
    live: bool = Query(default=False),
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.system_service.tech_health(live=live)


@router.post(
    "/cv/rebuild",
    response_model=CVRebuildResponse,
    summary="Rebuild EN and FR LaTeX CVs to PDF",
    dependencies=[Depends(rate_limit("cv_rebuild", sensitive=True))],
)
def rebuild_cvs(
    _principal: Principal = Depends(require_scopes(SCOPE_EXECUTIONS_WRITE)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.system_service.rebuild_cvs()


@router.post(
    "/stop",
    response_model=StopAllResponse,
    summary="Cooperatively stop all active API executions and CLI runs",
    dependencies=[Depends(rate_limit("system_stop", sensitive=True))],
)
def stop_all(
    _principal: Principal = Depends(require_scopes(SCOPE_EXECUTIONS_WRITE)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.system_service.stop_all()


@router.get(
    "/export/download",
    summary="Export the current jobs database to Excel (.xlsx) and stream download",
    dependencies=[Depends(rate_limit("export_download", sensitive=True))],
)
def export_download(
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> FileResponse:
    path = container.system_service.export_excel_file()
    return FileResponse(
        path=str(path),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="agentic_job_os_export.xlsx",
    )
