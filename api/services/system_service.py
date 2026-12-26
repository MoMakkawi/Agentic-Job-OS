"""System health, readiness, status, and resource metrics service."""

from __future__ import annotations

import os
import time
from typing import Any, Optional

from api.config import APISettings
from api.middleware.request_id import RequestMetrics
from api.persistence.store import APIStore, utc_now_iso
from api.security.redaction import redact_value
from layers.agentic.service import AgenticService
from layers.tracking.service import TrackingService
from shared.control import list_active_runs
from shared.db import JobStorage
from shared.models import SearchConfig

try:
    import psutil  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover
    psutil = None


class SystemService:
    """Provides liveness, readiness, pipeline status, and host resource metrics."""

    def __init__(
        self,
        *,
        settings: APISettings,
        app_config: SearchConfig,
        storage: JobStorage,
        store: APIStore,
        request_metrics: RequestMetrics,
        started_monotonic: float,
        worker: Optional[Any] = None,
    ) -> None:
        self.settings = settings
        self.app_config = app_config
        self.storage = storage
        self.store = store
        self.request_metrics = request_metrics
        self.started_monotonic = started_monotonic
        self.worker = worker

    def attach_worker(self, worker: Any) -> None:
        self.worker = worker

    def _uptime_seconds(self) -> float:
        return round(max(0.0, time.monotonic() - self.started_monotonic), 2)

    def _check_database(self) -> tuple[bool, dict[str, Any]]:
        try:
            info = self.store.ping()
            return True, {"status": "ok", **info}
        except Exception:
            return False, {"status": "error", "connected": False}

    def _check_worker(self) -> tuple[bool, dict[str, Any]]:
        if not self.settings.embedded_worker:
            return True, {"status": "external", "embedded": False, "running": None}
        if self.worker is None:
            return False, {"status": "stopped", "embedded": True, "running": False}
        snap = self.worker.status_snapshot()
        return bool(snap.get("running")), {"status": "ok" if snap.get("running") else "stopped", **snap}

    def liveness(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "agentic-job-os-api",
            "version": self.settings.service_version,
            "timestamp": utc_now_iso(),
        }

    def readiness(self) -> tuple[bool, dict[str, Any]]:
        db_ok, db_info = self._check_database()
        worker_ok, worker_info = self._check_worker()
        ready = db_ok and worker_ok
        payload = {
            "status": "ready" if ready else "not_ready",
            "checks": {
                "database": db_info,
                "worker": worker_info,
            },
            "timestamp": utc_now_iso(),
        }
        return ready, payload

    def health(self) -> tuple[bool, dict[str, Any]]:
        ready, ready_payload = self.readiness()
        payload = {
            "status": "healthy" if ready else "degraded",
            "liveness": "ok",
            "readiness": ready_payload["status"],
            "service": "agentic-job-os-api",
            "version": self.settings.service_version,
            "checks": ready_payload["checks"],
            "timestamp": utc_now_iso(),
        }
        return ready, payload

    def status(self) -> dict[str, Any]:
        _, db_info = self._check_database()
        _, worker_info = self._check_worker()
        pipeline_snap: dict[str, Any] = {}
        try:
            pipeline_snap = TrackingService(self.app_config, self.storage).status_snapshot()
        except Exception:
            pipeline_snap = {"error": "unavailable"}

        agentic_snap: dict[str, Any] = {}
        try:
            raw_agentic = AgenticService(self.app_config, self.storage).status_summary(check_health=False)
            agentic_snap = redact_value(
                {
                    "active_provider": raw_agentic.get("active_provider"),
                    "active_model": raw_agentic.get("active_model"),
                    "fallback_provider": raw_agentic.get("fallback_provider"),
                    "fallback_mode": raw_agentic.get("fallback_mode"),
                    "max_workers": raw_agentic.get("max_workers"),
                    "registered_providers": raw_agentic.get("registered_providers"),
                    "cv_tailoring_enabled": raw_agentic.get("cv_tailoring_enabled"),
                    "artifact_counts": raw_agentic.get("artifact_counts"),
                }
            )
        except Exception:
            agentic_snap = {"error": "unavailable"}

        cli_runs = []
        try:
            for r in list_active_runs(runtime_dir=self.settings.runtime_dir, prune_stale=True):
                cli_runs.append(
                    {
                        "run_id": r.run_id,
                        "pid": r.pid,
                        "command": r.command,
                        "started_at": r.started_at,
                    }
                )
        except Exception:
            cli_runs = []

        return {
            "service": "agentic-job-os-api",
            "environment": self.settings.env,
            "version": self.settings.service_version,
            "uptime_seconds": self._uptime_seconds(),
            "database": db_info,
            "worker": worker_info,
            "executions": self.store.count_executions_by_status(),
            "approvals": self.store.count_approvals_by_status(),
            "schedules": self.store.count_schedules(),
            "pipeline": redact_value(pipeline_snap),
            "agentic": agentic_snap,
            "active_cli_runs": cli_runs,
            "timestamp": utc_now_iso(),
        }

    def metrics(self) -> dict[str, Any]:
        resources: dict[str, Optional[float | int]] = {
            "pid": os.getpid(),
            "cpu_percent": None,
            "memory_rss_mb": None,
            "system_memory_percent": None,
            "disk_free_gb": None,
        }
        if psutil is not None:
            try:
                proc = psutil.Process(os.getpid())
                resources["cpu_percent"] = round(float(psutil.cpu_percent(interval=None)), 1)
                resources["memory_rss_mb"] = round(float(proc.memory_info().rss) / (1024 * 1024), 2)
                resources["system_memory_percent"] = round(float(psutil.virtual_memory().percent), 1)
                db_parent = str(self.store.db_path.parent.resolve())
                resources["disk_free_gb"] = round(
                    float(psutil.disk_usage(db_parent).free) / (1024 ** 3), 2
                )
            except Exception:
                pass

        return {
            "uptime_seconds": self._uptime_seconds(),
            "http": self.request_metrics.snapshot(),
            "executions": self.store.count_executions_by_status(),
            "approvals": self.store.count_approvals_by_status(),
            "schedules": self.store.count_schedules(),
            "resources": resources,
            "timestamp": utc_now_iso(),
        }
