"""Outreach workbench routes (swarm topology, drafts, real send, discard)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from api.dependencies import AppContainer, get_container, rate_limit, require_scopes
from api.schemas.outreach import (
    OutreachDiscardRequest,
    OutreachDiscardResponse,
    OutreachLoadJsonRequest,
    OutreachOverviewResponse,
    OutreachSendRequest,
    OutreachSendResponse,
)
from api.security.auth import SCOPE_READ, SCOPE_WORKFLOWS_RUN, Principal

router = APIRouter(prefix="/outreach", tags=["Outreach"])


@router.get(
    "",
    response_model=OutreachOverviewResponse,
    summary="Fetch Antigravity swarm topology, target companies, and cooldown ledger",
    dependencies=[Depends(rate_limit("read"))],
)
def get_outreach(
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.outreach_service.get_overview()


@router.post(
    "/send",
    response_model=OutreachSendResponse,
    summary="Send a human-reviewed outreach email via Microsoft Graph (or SMTP fallback)",
    dependencies=[Depends(rate_limit("outreach_send", sensitive=True))],
)
def send_outreach(
    payload: OutreachSendRequest,
    _principal: Principal = Depends(require_scopes(SCOPE_WORKFLOWS_RUN)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.outreach_service.send_email(payload.model_dump())


@router.post(
    "/discard",
    response_model=OutreachDiscardResponse,
    summary="Discard an outreach target from the active queue",
    dependencies=[Depends(rate_limit("outreach_discard", sensitive=True))],
)
def discard_outreach(
    payload: OutreachDiscardRequest,
    _principal: Principal = Depends(require_scopes(SCOPE_WORKFLOWS_RUN)),
    container: AppContainer = Depends(get_container),
) -> dict:
    tkey = container.outreach_service.discard_target(payload.company, payload.recipient_email)
    return {"status": "discarded", "target_key": tkey}


@router.post(
    "/load-json",
    response_model=OutreachOverviewResponse,
    summary="Reload or replace outreach targets from swarm_outreach.json",
    dependencies=[Depends(rate_limit("outreach_load", sensitive=True))],
)
def load_outreach_json(
    payload: OutreachLoadJsonRequest,
    _principal: Principal = Depends(require_scopes(SCOPE_WORKFLOWS_RUN)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.outreach_service.load_json(
        drafts=payload.drafts, clear_discarded=payload.clear_discarded
    )
