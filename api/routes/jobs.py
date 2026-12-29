"""Job opportunities routes (list, summary, detail, status update, motivation letter editor)."""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse

from api.dependencies import AppContainer, get_container, rate_limit, require_scopes
from api.schemas.common import PaginationMeta
from api.schemas.jobs import (
    JobDetail,
    JobFilterIdsResponse,
    JobLetterResponse,
    JobLetterUpdateRequest,
    JobListResponse,
    JobStatusUpdateRequest,
    JobSummaryStatsResponse,
)
from api.security.auth import SCOPE_EXECUTIONS_WRITE, SCOPE_READ, Principal

router = APIRouter(prefix="/jobs", tags=["Jobs"])


# Note: `/summary` MUST be declared before `/{job_id}` so FastAPI matches it explicitly.
@router.get(
    "/summary",
    response_model=JobSummaryStatsResponse,
    summary="High-signal Overview KPI counts and source breakdown",
    dependencies=[Depends(rate_limit("read"))],
)
def jobs_summary(
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.job_service.get_summary()


@router.get(
    "/ids",
    response_model=JobFilterIdsResponse,
    summary="Return ordered matching job IDs and letter counts for the active filter set",
    dependencies=[Depends(rate_limit("read"))],
)
def list_job_ids(
    status: Optional[str] = Query(default=None),
    source: Optional[str] = Query(default=None),
    title: Optional[str] = Query(default=None, max_length=200),
    id_filter: Optional[str] = Query(default=None, max_length=50),
    company: Optional[str] = Query(default=None),
    location: Optional[str] = Query(default=None),
    contract_type: Optional[str] = Query(default=None),
    language: Optional[str] = Query(default=None),
    tier: Optional[str] = Query(default=None),
    work_mode: Optional[str] = Query(default=None),
    min_score: Optional[int] = Query(default=None, ge=0, le=100),
    max_score: Optional[int] = Query(default=None, ge=0, le=100),
    max_age_days: Optional[int] = Query(default=None, ge=0, le=3650),
    has_letter: Optional[bool] = Query(default=None),
    easy_apply: Optional[bool] = Query(default=None),
    new_scrape: Optional[bool] = Query(default=None),
    exclude_duplicates: bool = Query(default=True),
    q: Optional[str] = Query(default=None, max_length=200),
    sort: Optional[str] = Query(default=None, max_length=300, description="Multi-column sort spec, e.g. match_score:desc,location:asc"),
    sort_by: Literal[
        "match_score",
        "tier",
        "location",
        "fetched_at",
        "posted_date",
        "updated_at",
        "company",
        "title",
        "status",
        "id",
        "contract_type",
        "language",
        "source",
        "easy_apply",
        "has_letter",
    ] = Query(default="match_score"),
    sort_order: Literal["asc", "desc"] = Query(default="desc"),
    skip_existing_letter: bool = Query(default=False),
    limit: Optional[int] = Query(default=None, ge=1, le=20000),
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.job_service.list_job_ids(
        status=status,
        source=source,
        title=title,
        id_filter=id_filter,
        company=company,
        location=location,
        contract_type=contract_type,
        language=language,
        tier=tier,
        work_mode=work_mode,
        min_score=min_score,
        max_score=max_score,
        max_age_days=max_age_days,
        has_letter=has_letter,
        easy_apply=easy_apply,
        new_scrape=new_scrape,
        exclude_duplicates=exclude_duplicates,
        q=q,
        sort=sort,
        sort_by=sort_by,
        sort_order=sort_order,
        skip_existing_letter=skip_existing_letter,
        limit=limit,
    )


@router.get(
    "",
    response_model=JobListResponse,
    summary="List discovered job opportunities with pagination, filtering, search, and sorting",
    dependencies=[Depends(rate_limit("read"))],
)
def list_jobs(
    status: Optional[str] = Query(default=None, description="Comma-separated job statuses (e.g. SHORTLISTED,SCORED)."),
    source: Optional[str] = Query(default=None, description="Single or comma-separated sources."),
    title: Optional[str] = Query(default=None, max_length=200),
    id_filter: Optional[str] = Query(default=None, max_length=50),
    company: Optional[str] = Query(default=None),
    location: Optional[str] = Query(default=None),
    contract_type: Optional[str] = Query(default=None, description="Single or comma-separated contract types."),
    language: Optional[str] = Query(default=None, description="Single or comma-separated languages."),
    tier: Optional[str] = Query(default=None, description="Comma-separated tiers (e.g. A,B)."),
    work_mode: Optional[str] = Query(default=None, description="Single or comma-separated work modes."),
    min_score: Optional[int] = Query(default=None, ge=0, le=100),
    max_score: Optional[int] = Query(default=None, ge=0, le=100),
    max_age_days: Optional[int] = Query(default=None, ge=0, le=3650),
    has_letter: Optional[bool] = Query(default=None),
    easy_apply: Optional[bool] = Query(default=None),
    new_scrape: Optional[bool] = Query(default=None),
    exclude_duplicates: bool = Query(default=True),
    q: Optional[str] = Query(default=None, max_length=200),
    sort: Optional[str] = Query(default=None, max_length=300, description="Multi-column sort spec, e.g. match_score:desc,location:asc"),
    sort_by: Literal[
        "match_score",
        "tier",
        "location",
        "fetched_at",
        "posted_date",
        "updated_at",
        "company",
        "title",
        "status",
        "id",
        "contract_type",
        "language",
        "source",
        "easy_apply",
        "has_letter",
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
        title=title,
        id_filter=id_filter,
        company=company,
        location=location,
        contract_type=contract_type,
        language=language,
        tier=tier,
        work_mode=work_mode,
        min_score=min_score,
        max_score=max_score,
        max_age_days=max_age_days,
        has_letter=has_letter,
        easy_apply=easy_apply,
        new_scrape=new_scrape,
        exclude_duplicates=exclude_duplicates,
        q=q,
        sort=sort,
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


@router.patch(
    "/{job_id}/status",
    response_model=JobDetail,
    summary="Update a job's pipeline status",
    dependencies=[Depends(rate_limit("job_status", sensitive=True))],
)
def update_job_status(
    job_id: str,
    payload: JobStatusUpdateRequest,
    _principal: Principal = Depends(require_scopes(SCOPE_EXECUTIONS_WRITE)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.job_service.update_status(job_id, payload.status)


@router.get(
    "/{job_id}/letter",
    response_model=JobLetterResponse,
    summary="Fetch editable motivation letter content for a job",
    dependencies=[Depends(rate_limit("read"))],
)
def get_job_letter(
    job_id: str,
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.job_service.get_letter(job_id)


@router.put(
    "/{job_id}/letter",
    response_model=JobLetterResponse,
    summary="Save edited motivation letter and regenerate one-page A4 Word (.docx)",
    dependencies=[Depends(rate_limit("job_letter", sensitive=True))],
)
def save_job_letter(
    job_id: str,
    payload: JobLetterUpdateRequest,
    _principal: Principal = Depends(require_scopes(SCOPE_EXECUTIONS_WRITE)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.job_service.save_letter(job_id, payload.model_dump())


@router.get(
    "/{job_id}/letter/download",
    summary="Download the job's Word (.docx) motivation letter",
    dependencies=[Depends(rate_limit("read"))],
)
def download_job_letter(
    job_id: str,
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> FileResponse:
    path = container.job_service.get_letter_download_path(job_id)
    return FileResponse(
        path=str(path),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=path.name,
    )
