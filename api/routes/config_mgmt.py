"""Configuration YAML and `.env` secrets routes (single-owner full access)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from api.dependencies import AppContainer, get_container, rate_limit, require_scopes
from api.schemas.config_mgmt import (
    ConfigDocumentResponse,
    ConfigUpdateRequest,
    SecretsResponse,
    SecretsUpdateRequest,
)
from api.security.auth import SCOPE_ADMIN, SCOPE_READ, Principal

router = APIRouter(prefix="/config", tags=["Configuration"])


# Note: `/secrets` MUST be registered before `/{config_name}` so FastAPI matches it explicitly.
@router.get(
    "/secrets",
    response_model=SecretsResponse,
    summary="List environment secrets from local .env",
    dependencies=[Depends(rate_limit("read"))],
)
def get_secrets(
    _principal: Principal = Depends(require_scopes(SCOPE_ADMIN)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.config_service.get_secrets()


@router.put(
    "/secrets",
    response_model=SecretsResponse,
    summary="Save environment secrets to local .env",
    dependencies=[Depends(rate_limit("config_write", sensitive=True))],
)
def update_secrets(
    payload: SecretsUpdateRequest,
    _principal: Principal = Depends(require_scopes(SCOPE_ADMIN)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.config_service.update_secrets([item.model_dump() for item in payload.items])


@router.get(
    "/{config_name}",
    response_model=ConfigDocumentResponse,
    summary="Read a managed YAML config file",
    dependencies=[Depends(rate_limit("read"))],
)
def get_config(
    config_name: str,
    _principal: Principal = Depends(require_scopes(SCOPE_READ)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.config_service.get_config(config_name)


@router.put(
    "/{config_name}",
    response_model=ConfigDocumentResponse,
    summary="Validate and save a managed YAML config file",
    dependencies=[Depends(rate_limit("config_write", sensitive=True))],
)
def update_config(
    config_name: str,
    payload: ConfigUpdateRequest,
    _principal: Principal = Depends(require_scopes(SCOPE_ADMIN)),
    container: AppContainer = Depends(get_container),
) -> dict:
    return container.config_service.update_config(
        config_name,
        raw_yaml=payload.raw_yaml,
        parsed=payload.parsed,
    )
