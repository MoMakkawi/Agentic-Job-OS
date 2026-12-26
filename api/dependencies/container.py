"""Dependency container wiring settings, persistence, worker, services, and auth."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Optional

from fastapi import Depends, Request, Security
from fastapi.security import HTTPAuthorizationCredentials

from api.config import APISettings
from api.exceptions.errors import (
    ForbiddenError,
    RateLimitExceededError,
    UnauthorizedError,
)
from api.middleware.rate_limit import SlidingWindowRateLimiter
from api.middleware.request_id import RequestMetrics
from api.persistence.store import APIStore
from api.security.auth import (
    OWNER_PRINCIPAL,
    Principal,
    TokenAuthenticator,
    api_key_scheme,
    bearer_scheme,
)
from api.services.application_service import ApplicationQueryService
from api.services.approval_service import ApprovalService
from api.services.config_service import ConfigManagementService
from api.services.execution_service import ExecutionService
from api.services.job_service import JobQueryService
from api.services.log_service import LogQueryService
from api.services.outreach_service import OutreachDashboardService
from api.services.registry import ExecutorFn, ServiceRegistry
from api.services.schedule_service import ScheduleService
from api.services.system_service import SystemService
from api.worker.runner import ExecutionWorker
from shared.db import JobStorage
from shared.logging import DEFAULT_LOG_PATH
from shared.models import SearchConfig, load_config


@dataclass
class AppContainer:
    settings: APISettings
    app_config: SearchConfig
    storage: JobStorage
    store: APIStore
    authenticator: TokenAuthenticator
    rate_limiter: SlidingWindowRateLimiter
    request_metrics: RequestMetrics
    registry: ServiceRegistry
    worker: ExecutionWorker
    system_service: SystemService
    execution_service: ExecutionService
    approval_service: ApprovalService
    schedule_service: ScheduleService
    job_service: JobQueryService
    application_service: ApplicationQueryService
    log_service: LogQueryService
    outreach_service: OutreachDashboardService
    config_service: ConfigManagementService
    started_monotonic: float


def build_container(
    settings: APISettings,
    *,
    agent_overrides: Optional[dict[str, ExecutorFn]] = None,
    workflow_overrides: Optional[dict[str, ExecutorFn]] = None,
) -> AppContainer:
    app_config = load_config(settings.app_config_path)
    if settings.db_path:
        app_config.storage.db_path = settings.db_path

    db_path = app_config.storage.db_path
    storage = JobStorage(db_path)
    store = APIStore(db_path)
    authenticator = TokenAuthenticator(settings)
    rate_limiter = SlidingWindowRateLimiter(
        default_limit=settings.rate_limit_default_per_min,
        sensitive_limit=settings.rate_limit_sensitive_per_min,
    )
    request_metrics = RequestMetrics()
    registry = ServiceRegistry(
        agent_overrides=agent_overrides,
        workflow_overrides=workflow_overrides,
    )
    started_monotonic = time.monotonic()

    execution_service = ExecutionService(
        config=app_config,
        store=store,
        registry=registry,
        max_retries=settings.max_execution_retries,
    )
    worker = ExecutionWorker(
        store=store,
        storage=storage,
        execution_service=execution_service,
        registry=registry,
        poll_interval_sec=settings.worker_poll_interval_sec,
        scheduler_enabled=settings.scheduler_enabled,
        scheduler_poll_interval_sec=settings.scheduler_poll_interval_sec,
    )
    execution_service.attach_worker(worker)

    system_service = SystemService(
        settings=settings,
        app_config=app_config,
        storage=storage,
        store=store,
        request_metrics=request_metrics,
        started_monotonic=started_monotonic,
        worker=worker,
        execution_service=execution_service,
    )
    approval_service = ApprovalService(store=store)
    schedule_service = ScheduleService(
        config=app_config,
        store=store,
        registry=registry,
    )
    job_service = JobQueryService(db_path=db_path, app_config=app_config)
    application_service = ApplicationQueryService(db_path=db_path)

    log_path = (
        settings.log_file
        if settings.log_file is not None
        else str(DEFAULT_LOG_PATH)
    )
    log_service = LogQueryService(store=store, pipeline_log_path=log_path or None)
    outreach_service = OutreachDashboardService(
        app_config=app_config,
        storage=storage,
        store=store,
        runtime_dir=settings.runtime_dir,
    )
    config_service = ConfigManagementService(env_path=".env")

    return AppContainer(
        settings=settings,
        app_config=app_config,
        storage=storage,
        store=store,
        authenticator=authenticator,
        rate_limiter=rate_limiter,
        request_metrics=request_metrics,
        registry=registry,
        worker=worker,
        system_service=system_service,
        execution_service=execution_service,
        approval_service=approval_service,
        schedule_service=schedule_service,
        job_service=job_service,
        application_service=application_service,
        log_service=log_service,
        outreach_service=outreach_service,
        config_service=config_service,
        started_monotonic=started_monotonic,
    )


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


def request_id_from_request(request: Request) -> str:
    return str(getattr(request.state, "request_id", None) or "req_unknown")


def client_ip_from_request(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def get_current_principal(
    request: Request,
    bearer: Optional[HTTPAuthorizationCredentials] = Security(bearer_scheme),
    api_key: Optional[str] = Security(api_key_scheme),
    container: AppContainer = Depends(get_container),
) -> Principal:
    raw_token: Optional[str] = None
    if bearer and bearer.credentials:
        raw_token = bearer.credentials
    elif api_key:
        raw_token = api_key

    # Single-user local workbench: allow tokenless access in development mode.
    if not raw_token:
        if container.settings.env == "development":
            return OWNER_PRINCIPAL
        raise UnauthorizedError(
            "INVALID_CREDENTIALS",
            "Missing or invalid API authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    principal = container.authenticator.authenticate(raw_token)
    if principal is None:
        if not container.authenticator.is_configured:
            raise UnauthorizedError(
                "AUTH_NOT_CONFIGURED",
                "API authentication tokens are not configured on this server.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        raise UnauthorizedError(
            "INVALID_CREDENTIALS",
            "Missing or invalid API authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return principal


def require_scopes(*scopes: str) -> Callable[..., Principal]:
    def _checker(
        request: Request,
        principal: Principal = Depends(get_current_principal),
        container: AppContainer = Depends(get_container),
    ) -> Principal:
        if not principal.has_scopes(scopes):
            try:
                container.store.record_audit(
                    actor=principal.subject,
                    action="auth.scope_denied",
                    resource_type="endpoint",
                    resource_id=f"{request.method} {request.url.path}",
                    outcome="denied",
                    request_id=request_id_from_request(request),
                    client_ip=client_ip_from_request(request),
                    details={"required_scopes": list(scopes), "role": principal.role},
                )
            except Exception:
                pass
            raise ForbiddenError(
                "INSUFFICIENT_SCOPE",
                "Authenticated principal does not have permission for this operation.",
                details={"required_scopes": list(scopes)},
            )
        return principal

    return _checker


def rate_limit(bucket: str, *, sensitive: bool = False) -> Callable[..., None]:
    def _limiter(
        request: Request,
        container: AppContainer = Depends(get_container),
    ) -> None:
        ip = client_ip_from_request(request)
        allowed, retry_after = container.rate_limiter.check(
            bucket,
            ip,
            sensitive=sensitive,
        )
        if not allowed:
            raise RateLimitExceededError(
                "RATE_LIMIT_EXCEEDED",
                f"Rate limit exceeded. Retry after {retry_after} seconds.",
                headers={"Retry-After": str(retry_after)},
                details={"retry_after_seconds": retry_after},
            )

    return _limiter
