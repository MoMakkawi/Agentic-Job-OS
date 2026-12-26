"""Environment-based API configuration using Pydantic Settings v2."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_DEFAULT_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]


class APISettings(BaseSettings):
    """Runtime settings loaded from `JOBOS_API_*` environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_prefix="JOBOS_API_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Literal["development", "production"] = "development"
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    app_config_path: str = "config/app.yaml"
    db_path: Optional[str] = None
    log_file: Optional[str] = None
    runtime_dir: Optional[str] = None

    # Single-user authentication token (legacy role tokens kept as fallbacks)
    api_token: str = ""
    admin_token: str = ""
    operator_token: str = ""
    read_token: str = ""

    # CORS (comma-separated origins)
    cors_origins: str = ""

    # OpenAPI / Swagger UI toggle (defaults: True in dev, False in prod)
    enable_docs: Optional[bool] = None

    # Request limits & rate limiting
    max_request_bytes: int = Field(default=1_048_576, ge=1024, le=50_000_000)
    rate_limit_default_per_min: int = Field(default=120, ge=1, le=100_000)
    rate_limit_sensitive_per_min: int = Field(default=20, ge=1, le=10_000)

    # Worker & scheduler runtime settings
    embedded_worker: bool = True
    scheduler_enabled: bool = True
    worker_poll_interval_sec: float = Field(default=0.5, ge=0.05, le=30.0)
    scheduler_poll_interval_sec: float = Field(default=5.0, ge=0.1, le=300.0)
    shutdown_timeout_sec: float = Field(default=10.0, ge=1.0, le=120.0)
    max_execution_retries: int = Field(default=3, ge=0, le=20)
    service_version: str = "1.0.0"

    @property
    def cors_origins_list(self) -> list[str]:
        raw = (self.cors_origins or "").strip()
        if not raw:
            return list(_DEV_DEFAULT_ORIGINS) if self.env == "development" else []
        return [o.strip().rstrip("/") if o.strip() != "*" else "*" for o in raw.split(",") if o.strip()]

    @property
    def docs_enabled(self) -> bool:
        if self.enable_docs is not None:
            return bool(self.enable_docs)
        return self.env == "development"

    @property
    def effective_token(self) -> str:
        for candidate in (self.api_token, self.admin_token, self.operator_token, self.read_token):
            val = (candidate or "").strip()
            if val:
                return val
        return ""

    @property
    def has_any_token(self) -> bool:
        return bool(self.effective_token)

    def validate_runtime_security(self) -> None:
        """Fail closed in production when auth tokens or CORS are misconfigured."""
        if self.env == "production":
            if not self.has_any_token:
                raise RuntimeError(
                    "Production startup blocked: configure JOBOS_API_TOKEN "
                    "(or legacy JOBOS_API_ADMIN_TOKEN)."
                )
            if "*" in self.cors_origins_list:
                raise RuntimeError(
                    "Production startup blocked: wildcard '*' CORS origin is not allowed."
                )
