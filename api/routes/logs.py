"""Unified logging and monitoring routes (all entries redacted)."""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from api.dependencies import AppContainer, get_container, rate_limit, require_scopes
from api.schemas.common import PaginationMeta
from api.schemas.logs import LogListResponse, LogStatsResponse
from api.security.auth import SCOPE_READ, Principal

router = APIRouter(prefix="/logs", tags=["Logs"])

_ALLOWED_SEVERITIES = {"SUCCESS", "DEBUG", "INFO", "WARN", "WARNING", "ERROR", "CRITICAL"}


@router.get(
    "/stats",
    response_model=LogStatsResponse,
    summary="Summary KPI statistics for the Logs screen",
    dependencies=[Depends(rate_limit("read"))],
)
def logs_stats(
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.log_service.get_stats()


@router.get(
    "",
    response_model=LogListResponse,
    summary="Query redacted logs across executions, audits, and pipeline JSONL",
    dependencies=[Depends(rate_limit("read"))],
)
def list_logs(
    source: Literal["all", "execution", "audit", "pipeline"] = Query(default="all"),
    severity: Optional[str] = Query(
        default=None,
        description="Single or comma-separated severities (SUCCESS, DEBUG, INFO, WARN, WARNING, ERROR, CRITICAL).",
    ),
    execution_id: Optional[str] = Query(default=None),
    layer: Optional[str] = Query(default=None, max_length=300),
    q: Optional[str] = Query(default=None, max_length=200),
    since: Optional[str] = Query(default=None, description="Inclusive ISO-8601 UTC lower bound."),
    until: Optional[str] = Query(default=None, description="Inclusive ISO-8601 UTC upper bound."),
    sort_order: Literal["asc", "desc"] = Query(default="desc"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    if severity:
        tokens = [s.strip().upper() for s in severity.split(",") if s.strip()]
        invalid = [t for t in tokens if t not in _ALLOWED_SEVERITIES]
        if invalid:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid severity value(s): {', '.join(invalid)}",
            )
    items, total = container.log_service.list_logs(
        source=source,
        severity=severity,
        execution_id=execution_id,
        layer=layer,
        q=q,
        since=since,
        until=until,
        sort_order=sort_order,
        limit=limit,
        offset=offset,
    )
    return {
        "items": items,
        "pagination": PaginationMeta(
            total=total, limit=limit, offset=offset, has_more=(offset + len(items)) < total
        ),
    }
