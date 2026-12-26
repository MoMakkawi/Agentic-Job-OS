"""FastAPI application factory for Agentic Job OS (`/api/v1/`)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from api.config import APISettings
from api.dependencies import build_container
from api.exceptions import register_exception_handlers
from api.middleware import (
    BodySizeLimitMiddleware,
    RequestIDMiddleware,
    SecurityHeadersMiddleware,
)
from api.routes import api_v1_router
from api.services.registry import ExecutorFn
from shared.logging import configure_logging, get_logger

logger = get_logger("api")


def create_app(
    settings: Optional[APISettings] = None,
    *,
    agent_overrides: Optional[dict[str, ExecutorFn]] = None,
    workflow_overrides: Optional[dict[str, ExecutorFn]] = None,
    start_worker: Optional[bool] = None,
    configure_app_logging: bool = True,
) -> FastAPI:
    """Create and configure the modular monolith FastAPI application."""
    load_dotenv()
    cfg = settings or APISettings()
    cfg.validate_runtime_security()

    if configure_app_logging:
        log_target = cfg.log_file if cfg.log_file is not None else "__DEFAULT__"
        configure_logging(log_file=log_target)

    container = build_container(
        cfg,
        agent_overrides=agent_overrides,
        workflow_overrides=workflow_overrides,
    )
    should_start_worker = cfg.embedded_worker if start_worker is None else bool(start_worker)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "Starting Agentic Job OS API v%s (env=%s, embedded_worker=%s, docs=%s).",
            cfg.service_version,
            cfg.env,
            should_start_worker,
            cfg.docs_enabled,
        )
        if not cfg.has_any_token:
            logger.warning(
                "No API tokens configured. Protected endpoints will return 401. "
                "Generate tokens via `python -m api.security.keygen`."
            )
        if should_start_worker:
            container.worker.start(recover_stale=True)
        try:
            yield
        finally:
            if should_start_worker:
                container.worker.stop(timeout_sec=cfg.shutdown_timeout_sec)
            logger.info("Agentic Job OS API shutdown complete.")

    app = FastAPI(
        title="Agentic Job OS API",
        version=cfg.service_version,
        description=(
            "Modular monolith REST API exposing Agentic Job OS scraping, cleaning, "
            "scoring, motivation letters, outreach drafts (human-in-the-loop, never auto-applying), "
            "approvals, persistent async execution, and scheduling."
        ),
        docs_url="/docs" if cfg.docs_enabled else None,
        redoc_url="/redoc" if cfg.docs_enabled else None,
        openapi_url="/openapi.json" if cfg.docs_enabled else None,
        lifespan=lifespan,
    )
    app.state.container = container

    # Middleware order: Starlette wraps LIFO, so add CORS inner-most relative to RequestID/Headers.
    cors_origins = cfg.cors_origins_list
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "X-API-Key", "Content-Type", "X-Request-ID", "Idempotency-Key"],
            expose_headers=["X-Request-ID", "Retry-After"],
        )

    app.add_middleware(BodySizeLimitMiddleware, max_bytes=cfg.max_request_bytes)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(RequestIDMiddleware, metrics=container.request_metrics)

    register_exception_handlers(app)
    app.include_router(api_v1_router)

    # Serve built React dashboard if present (dashboard/dist/index.html)
    dist_dir = Path(__file__).resolve().parent.parent / "dashboard" / "dist"
    index_file = dist_dir / "index.html"
    if index_file.is_file():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="dashboard-assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def serve_dashboard(full_path: str):
            clean = (full_path or "").lstrip("/")
            if clean.startswith(("api/", "docs", "redoc", "openapi.json")):
                raise HTTPException(status_code=404, detail="Not found")
            if clean:
                candidate = (dist_dir / clean).resolve()
                try:
                    candidate.relative_to(dist_dir.resolve())
                except ValueError:
                    raise HTTPException(status_code=404, detail="Not found")
                if candidate.is_file():
                    return FileResponse(str(candidate))
            return FileResponse(str(index_file))

    return app


app = create_app()
