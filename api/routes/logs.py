"""Unified logging and monitoring routes (all entries redacted)."""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query

from api.dependencies import AppContainer, get_container, rate_limit, require_scopes
from api.schemas.common import PaginationMeta
from api.schemas.logs import LogListResponse
from api.security.auth import SCOPE_READ, Principal

router = APIRouter(prefix="/logs", tags=["Logs"])


@router.get(
    "",
    response_model=LogListResponse,
    summary="Query redacted logs across executions, audits, and pipeline JSONL",
    dependencies=[Depends(rate_limit("read"))],
)
def list_logs(
    source: Literal["all", "execution", "audit", "pipeline"] = Query(default="all"),
    severity: Optional[Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]] = Query(default=None),
    execution_id: Optional[str] = Query(default=None),
    layer: Optional[str] = Query(default=None, max_length=60),
    since: Optional[str] = Query(default=None, description="Inclusive ISO-8601 UTC lower bound."),
    until: Optional[str] = Query(default=None, description="Inclusive ISO-8601 UTC upper bound."),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    items, total = container.log_service.list_logs(
        source=source,
        severity=severity,
        execution_id=execution_id,
        layer=layer,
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
