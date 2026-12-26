"""System health, readiness, status, and resource metrics service."""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Optional

from api.config import APISettings
from api.middleware.request_id import RequestMetrics
from api.persistence.store import APIStore, utc_now_iso
from api.security.redaction import redact_value
from layers.agentic.config import load_agentic_config
from layers.agentic.service import AgenticService
from layers.tracking.service import TrackingService
from shared.control import list_active_runs, send_stop_command
from shared.cv_builder import (
    compute_cv_source_fingerprint,
    ensure_cv_pdfs_up_to_date,
    target_pdf_for_tex,
)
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
        execution_service: Optional[Any] = None,
    ) -> None:
        self.settings = settings
        self.app_config = app_config
        self.storage = storage
        self.store = store
        self.request_metrics = request_metrics
        self.started_monotonic = started_monotonic
        self.worker = worker
        self.execution_service = execution_service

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

    def _collect_cv_builds(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        cv_map = self.app_config.cv_paths or {}
        if not cv_map and self.app_config.cv_path:
            cv_map = {"en": self.app_config.cv_path}
        for lang, tex_raw in cv_map.items():
            tex_path = Path(tex_raw)
            pdf_path = target_pdf_for_tex(tex_path, self.app_config.cv_pdf_filename)
            sha = compute_cv_source_fingerprint(tex_path)[:8] if tex_path.exists() else "missing"
            exists = pdf_path.is_file() and pdf_path.stat().st_size > 0
            results.append(
                {
                    "lang": str(lang).upper(),
                    "tex_path": str(tex_path).replace("\\", "/"),
                    "pdf_path": str(pdf_path).replace("\\", "/"),
                    "pdf_name": pdf_path.name,
                    "sha1": sha,
                    "status": "OK" if exists else "MISSING",
                }
            )
        return results

    def tech_health(self, *, live: bool = False) -> dict[str, Any]:
        # 1. Database WAL & page stats
        db_file = Path(self.store.db_path)
        size_mb = round(db_file.stat().st_size / (1024 * 1024), 2) if db_file.is_file() else 0.0
        journal_mode = "unknown"
        page_count = 0
        last_run_at = "—"
        sources_list: list[dict[str, Any]] = []
        db_ok = False
        try:
            with closing(sqlite3.connect(str(db_file), timeout=5.0)) as conn:
                conn.row_factory = sqlite3.Row
                jm = conn.execute("PRAGMA journal_mode").fetchone()
                pc = conn.execute("PRAGMA page_count").fetchone()
                journal_mode = str(jm[0]).upper() if jm else "UNKNOWN"
                page_count = int(pc[0]) if pc else 0
                db_ok = True
                try:
                    rr = conn.execute("SELECT run_at FROM runs ORDER BY id DESC LIMIT 1").fetchone()
                    if rr and rr["run_at"]:
                        last_run_at = str(rr["run_at"]).replace("T", " ")[:16]
                except sqlite3.OperationalError:
                    pass
                rows = conn.execute(
                    """
                    SELECT
                        CASE
                            WHEN LOWER(source) LIKE 'ats:%' THEN 'ats_boards'
                            WHEN LOWER(source) LIKE 'company:%' THEN 'companies'
                            ELSE LOWER(source)
                        END AS grp,
                        COUNT(*) AS cnt,
                        MAX(fetched_at) AS max_fetched
                    FROM jobs
                    GROUP BY grp
                    ORDER BY cnt DESC
                    """
                ).fetchall()
                for r in rows:
                    ts = str(r["max_fetched"] or last_run_at).replace("T", " ")[:16]
                    sources_list.append(
                        {
                            "source": str(r["grp"] or "unknown"),
                            "last_run": ts or "—",
                            "fetched": int(r["cnt"] or 0),
                            "http_summary": "200",
                            "status": "OK",
                        }
                    )
        except Exception:
            db_ok = False

        cli_runs = []
        try:
            cli_runs = list_active_runs(runtime_dir=self.settings.runtime_dir, prune_stale=True)
        except Exception:
            cli_runs = []

        # 2. Providers (RAGaRenn, Ollama, Microsoft Graph)
        ragarenn_status = "Standby"
        ragarenn_detail = "API key missing"
        ragarenn_latency: Optional[int] = None
        ragarenn_ok = False
        ollama_model = "qwen3.8:27b"
        ollama_status = "Standby"
        graph_status = "Missing token"
        graph_detail = "Not authorized"
        try:
            acfg = load_agentic_config(self.app_config.agentic_path, app_config=self.app_config)
            r_cfg = acfg.llm.providers.get("ragarenn")
            o_cfg = acfg.llm.providers.get("ollama")
            if o_cfg and o_cfg.model:
                ollama_model = o_cfg.model
            api_key_env = r_cfg.api_key_env if r_cfg else "RAGARENN_API_KEY"
            has_key = bool((os.getenv(api_key_env) or "").strip())
            if has_key:
                ragarenn_ok = True
                ragarenn_status = "Online"
                ragarenn_detail = "Configured"
                if live and r_cfg and r_cfg.base_url:
                    import requests

                    t0 = time.monotonic()
                    try:
                        resp = requests.get(
                            f"{r_cfg.base_url.rstrip('/')}/models",
                            headers={"Authorization": f"Bearer {os.getenv(api_key_env, '').strip()}"},
                            timeout=4.0,
                        )
                        ragarenn_latency = int((time.monotonic() - t0) * 1000)
                        if 200 <= resp.status_code < 300:
                            ragarenn_detail = f"Online · {ragarenn_latency}ms"
                        else:
                            ragarenn_ok = False
                            ragarenn_status = f"HTTP {resp.status_code}"
                            ragarenn_detail = f"HTTP {resp.status_code}"
                    except Exception as exc:
                        ragarenn_ok = False
                        ragarenn_status = "Offline"
                        ragarenn_detail = str(exc)[:60]
            acct = acfg.outreach.resolve_account()
            cache_path = Path(acct.token_cache if acct else "data/runtime/ms_token_cache.bin")
            if cache_path.is_file() and cache_path.stat().st_size > 0:
                graph_status = "Token valid"
                graph_detail = f"Cached ({acct.alias if acct else 'hotmail'})"
            elif (os.getenv("SMTP_HOST") or "").strip():
                graph_status = "SMTP ready"
                graph_detail = os.getenv("SMTP_HOST", "")
        except Exception:
            pass

        # 3. CV Builds
        cv_builds = self._collect_cv_builds()
        cv_ok = bool(cv_builds) and all(item["status"] == "OK" for item in cv_builds)
        sources_ok = len(sources_list) > 0
        checks = {
            "sources": sources_ok,
            "db_wal": db_ok and journal_mode == "WAL",
            "ragarenn": ragarenn_ok,
            "cv_pdf": cv_ok,
        }
        ok_count = sum(1 for v in checks.values() if v)

        return {
            "ok_count": ok_count,
            "total_count": 4,
            "checks": checks,
            "sources": sources_list,
            "database": {
                "path": str(db_file).replace("\\", "/"),
                "size_mb": size_mb,
                "journal_mode": journal_mode,
                "page_count": page_count,
                "lock_status": "LOCKED" if cli_runs else "UNLOCKED",
            },
            "providers": {
                "ragarenn": {
                    "status": ragarenn_status,
                    "detail": ragarenn_detail,
                    "latency_ms": ragarenn_latency,
                },
                "ollama": {
                    "model": ollama_model,
                    "status": ollama_status,
                },
                "graph": {
                    "status": graph_status,
                    "detail": graph_detail,
                },
            },
            "cv_builds": cv_builds,
            "timestamp": utc_now_iso(),
        }

    def rebuild_cvs(self) -> dict[str, Any]:
        ensure_cv_pdfs_up_to_date(self.app_config, force=True)
        return {"cv_builds": self._collect_cv_builds()}

    def stop_all(self) -> dict[str, Any]:
        cancelled: list[str] = []
        if self.execution_service is not None:
            for st in ("queued", "running"):
                rows, _ = self.store.list_executions(status=st, limit=50, offset=0)
                for row in rows:
                    try:
                        self.execution_service.cancel_execution(
                            row["execution_id"], actor="owner"
                        )
                        cancelled.append(row["execution_id"])
                    except Exception:
                        pass
        cli_res = send_stop_command(
            runtime_dir=self.settings.runtime_dir,
            force=False,
            wait_sec=2.0,
            reason="Dashboard Stop button",
        )
        return {
            "cancelled_executions": cancelled,
            "stopped_cli_runs": cli_res,
        }

    def export_excel_file(self) -> Path:
        return TrackingService(self.app_config, self.storage).export_excel()
