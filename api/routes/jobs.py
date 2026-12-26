"""Read-only job opportunities routes."""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query

from api.dependencies import AppContainer, get_container, rate_limit, require_scopes
from api.schemas.common import PaginationMeta
from api.schemas.jobs import JobDetail, JobListResponse
from api.security.auth import SCOPE_READ, Principal

router = APIRouter(prefix="/jobs", tags=["Jobs"])


@router.get(
    "",
    response_model=JobListResponse,
    summary="List discovered job opportunities with pagination, filtering, search, and sorting",
    dependencies=[Depends(rate_limit("read"))],
)
def list_jobs(
    status: Optional[str] = Query(default=None, description="Comma-separated job statuses (e.g. SHORTLISTED,SCORED)."),
    source: Optional[str] = Query(default=None),
    company: Optional[str] = Query(default=None),
    location: Optional[str] = Query(default=None),
    contract_type: Optional[str] = Query(default=None),
    language: Optional[str] = Query(default=None),
    tier: Optional[str] = Query(default=None, description="Comma-separated tiers (e.g. A,B)."),
    work_mode: Optional[str] = Query(default=None),
    min_score: Optional[int] = Query(default=None, ge=0, le=100),
    max_score: Optional[int] = Query(default=None, ge=0, le=100),
    has_letter: Optional[bool] = Query(default=None),
    q: Optional[str] = Query(default=None, max_length=200),
    sort_by: Literal[
        "match_score", "fetched_at", "posted_date", "updated_at", "company", "title", "status", "id"
    ] = Query(default="match_score"),
    sort_order: Literal["asc", "desc"] = Query(default="desc"),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    items, total = container.job_service.list_jobs(
        status=status,
        source=source,
        company=company,
        location=location,
        contract_type=contract_type,
        language=language,
        tier=tier,
        work_mode=work_mode,
        min_score=min_score,
        max_score=max_score,
        has_letter=has_letter,
        q=q,
        sort_by=sort_by,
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


@router.get(
    "/{job_id}",
    response_model=JobDetail,
    summary="Retrieve full details, cleaning record, evaluation, and artifacts for a job",
    dependencies=[Depends(rate_limit("read"))],
)
def get_job(
    job_id: str,
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.job_service.get_job(job_id)
