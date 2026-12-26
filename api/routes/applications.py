"""Read-only application pipeline routes (auto-submission intentionally not exposed)."""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query

from api.dependencies import AppContainer, get_container, rate_limit, require_scopes
from api.schemas.applications import ApplicationDetail, ApplicationListResponse
from api.schemas.common import PaginationMeta
from api.security.auth import SCOPE_READ, Principal

router = APIRouter(prefix="/applications", tags=["Applications"])


@router.get(
    "",
    response_model=ApplicationListResponse,
    summary="List application pipeline entries (shortlisted/drafted/applied jobs and outreach drafts)",
    dependencies=[Depends(rate_limit("read"))],
)
def list_applications(
    kind: Optional[Literal["job", "outreach_draft"]] = Query(default=None),
    status: Optional[str] = Query(default=None),
    company: Optional[str] = Query(default=None),
    tier: Optional[str] = Query(default=None),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    items, total = container.application_service.list_applications(
        kind=kind,
        status=status,
        company=company,
        tier=tier,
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
    "/{application_id}",
    response_model=ApplicationDetail,
    summary="Retrieve application pipeline item details (`job:<id>` or `outreach:<id>`)",
    dependencies=[Depends(rate_limit("read"))],
)
def get_application(
    application_id: str,
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.application_service.get_application(application_id)
