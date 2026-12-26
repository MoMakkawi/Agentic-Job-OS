"""Persistent background execution worker and leader-elected scheduler loop."""

from __future__ import annotations

import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from api.exceptions.errors import APIError
from api.persistence.store import APIStore, utc_now_iso
from api.security.redaction import redact_string, redact_value
from api.services.execution_service import ExecutionService
from api.services.registry import ServiceRegistry
from api.worker.cron import compute_next_run
from api.worker.state_machine import ExecutionStatus
from shared.control import RunCancelledError, RunController
from shared.db import JobStorage
from shared.logging import get_logger

logger = get_logger("api.worker")


class _ExecutionLogHandler(logging.Handler):
    """Captures `jobos.*` logs emitted on the execution thread into `api_execution_logs`."""

    def __init__(self, store: APIStore, execution_id: str, thread_id: int) -> None:
        super().__init__(level=logging.INFO)
        self.store = store
        self.execution_id = execution_id
        self.thread_id = thread_id
        self._guard = threading.local()

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread != self.thread_id:
            return
        if record.name.startswith("jobos.api.access"):
            return
        if getattr(self._guard, "in_emit", False):
            return
        self._guard.in_emit = True
        try:
            layer = record.name.split(".", 1)[1] if "." in record.name else record.name
            extra = getattr(record, "event_data", None)
            data = redact_value(extra) if isinstance(extra, dict) else {}
            self.store.append_execution_log(
                self.execution_id,
                level=record.levelname,
                layer=layer,
                message=redact_string(record.getMessage()),
                data=data,
            )
        except Exception:
            pass
        finally:
            self._guard.in_emit = False


class ExecutionWorker:
    """Single-process persistent SQLite worker with cooperative cancel & leader-elected scheduling."""

    def __init__(
        self,
        *,
        store: APIStore,
        storage: JobStorage,
        execution_service: ExecutionService,
        registry: ServiceRegistry,
        worker_id: Optional[str] = None,
        poll_interval_sec: float = 0.5,
        scheduler_enabled: bool = True,
        scheduler_poll_interval_sec: float = 5.0,
    ) -> None:
        self.store = store
        self.storage = storage
        self.execution_service = execution_service
        self.registry = registry
        self.worker_id = worker_id or f"worker_{os.getpid()}_{uuid.uuid4().hex[:6]}"
        self.poll_interval_sec = max(0.05, float(poll_interval_sec))
        self.scheduler_enabled = bool(scheduler_enabled)
        self.scheduler_poll_interval_sec = max(0.1, float(scheduler_poll_interval_sec))

        self._stop_event = threading.Event()
        self._state_lock = threading.Lock()
        self._executor_thread: Optional[threading.Thread] = None
        self._scheduler_thread: Optional[threading.Thread] = None
        self._active_execution_id: Optional[str] = None
        self._active_controller: Optional[RunController] = None
        self._is_scheduler_leader: bool = False
        self._running: bool = False

    def start(self, *, recover_stale: bool = True) -> None:
        with self._state_lock:
            if self._running:
                return
            self._stop_event.clear()
            if recover_stale:
                recovered = self.store.recover_stale_executions()
                if recovered["failed"] or recovered["cancelled"]:
                    logger.warning(
                        "Recovered stale executions on startup: failed=%d cancelled=%d",
                        recovered["failed"],
                        recovered["cancelled"],
                    )
            self._executor_thread = threading.Thread(
                target=self._executor_loop,
                name=f"jobos-exec-{self.worker_id}",
                daemon=True,
            )
            self._executor_thread.start()
            if self.scheduler_enabled:
                self._scheduler_thread = threading.Thread(
                    target=self._scheduler_loop,
                    name=f"jobos-sched-{self.worker_id}",
                    daemon=True,
                )
                self._scheduler_thread.start()
            self._running = True
            logger.info(
                "Worker %s started (scheduler=%s).",
                self.worker_id,
                "enabled" if self.scheduler_enabled else "disabled",
            )

    def stop(self, timeout_sec: float = 10.0) -> None:
        self._stop_event.set()
        with self._state_lock:
            ctrl = self._active_controller
            exec_thread = self._executor_thread
            sched_thread = self._scheduler_thread
        if ctrl is not None:
            ctrl.request_stop("Worker shutting down")

        per_join = max(0.5, float(timeout_sec) / 2.0)
        if exec_thread is not None:
            exec_thread.join(timeout=per_join)
        if sched_thread is not None:
            sched_thread.join(timeout=per_join)

        try:
            self.store.release_lock("scheduler_leader", self.worker_id)
        except Exception:
            pass

        with self._state_lock:
            self._executor_thread = None
            self._scheduler_thread = None
            self._active_execution_id = None
            self._active_controller = None
            self._is_scheduler_leader = False
            self._running = False
        logger.info("Worker %s stopped.", self.worker_id)

    def request_cancel(self, execution_id: str) -> bool:
        with self._state_lock:
            if self._active_execution_id == execution_id and self._active_controller is not None:
                self._active_controller.request_stop("Cancelled via API")
                return True
        return False

    def status_snapshot(self) -> dict[str, Any]:
        with self._state_lock:
            exec_alive = bool(self._executor_thread and self._executor_thread.is_alive())
            sched_alive = bool(self._scheduler_thread and self._scheduler_thread.is_alive())
            return {
                "worker_id": self.worker_id,
                "embedded": True,
                "running": bool(self._running and exec_alive),
                "active_execution_id": self._active_execution_id,
                "scheduler_enabled": self.scheduler_enabled,
                "scheduler_running": sched_alive,
                "scheduler_leader": self._is_scheduler_leader,
            }

    def _executor_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                record = self.store.claim_next_queued_execution(self.worker_id)
            except Exception as exc:
                logger.error("Failed polling execution queue: %s", redact_string(str(exc)))
                self._stop_event.wait(self.poll_interval_sec)
                continue

            if record is None:
                self._stop_event.wait(self.poll_interval_sec)
                continue

            self._run_execution(record)

    def _run_execution(self, record: dict[str, Any]) -> None:
        exec_id = str(record["execution_id"])
        kind = str(record["kind"])
        target_id = str(record["target_id"])
        params = dict(record.get("params") or {})

        self.store.append_execution_log(
            exec_id,
            level="INFO",
            layer="worker",
            message=f"Worker {self.worker_id} started {kind} '{target_id}'.",
            data={"worker_id": self.worker_id},
        )

        ctrl = RunController(
            command=f"api:{kind}:{target_id}",
            enable_signals=False,
            enable_keyboard=False,
            enable_file_watch=False,
            show_hint=False,
        )
        with self._state_lock:
            self._active_execution_id = exec_id
            self._active_controller = ctrl

        watcher_stop = threading.Event()

        def _watch_cancel_flag() -> None:
            while not watcher_stop.wait(0.25):
                if self._stop_event.is_set():
                    ctrl.request_stop("Worker shutting down")
                    return
                try:
                    cur = self.store.get_execution(exec_id)
                    if cur and cur["status"] == ExecutionStatus.CANCEL_REQUESTED.value:
                        ctrl.request_stop("Cancelled via API")
                        return
                except Exception:
                    continue

        watcher = threading.Thread(
            target=_watch_cancel_flag,
            name=f"cancel-watch-{exec_id[-6:]}",
            daemon=True,
        )
        watcher.start()

        root_logger = logging.getLogger("jobos")
        log_handler = _ExecutionLogHandler(self.store, exec_id, threading.get_ident())
        root_logger.addHandler(log_handler)

        try:
            if kind == "agent":
                spec = self.registry.get_agent(target_id)
                executor = spec.executor
            else:
                spec = self.registry.get_workflow(target_id)
                executor = spec.executor

            with ctrl:
                result = executor(self.execution_service.config, self.storage, params, ctrl.stop_event)

            cancelled = bool(
                ctrl.stop_event.is_set()
                or (isinstance(result, dict) and result.get("stopped") is True)
            )
            if cancelled:
                self._finalize(
                    exec_id,
                    ExecutionStatus.CANCELLED,
                    result=result if isinstance(result, dict) else {"value": result},
                    error_code="CANCELLED",
                    error_message=ctrl.stop_reason or "Execution stopped cooperatively.",
                )
            else:
                self._finalize(
                    exec_id,
                    ExecutionStatus.COMPLETED,
                    result=result if isinstance(result, dict) else {"value": result},
                )
        except RunCancelledError as exc:
            self._finalize(
                exec_id,
                ExecutionStatus.CANCELLED,
                error_code="CANCELLED",
                error_message=str(exc) or "Execution cancelled cooperatively.",
            )
        except APIError as exc:
            self._finalize(
                exec_id,
                ExecutionStatus.FAILED,
                error_code=exc.code,
                error_message=redact_string(exc.message),
            )
        except Exception as exc:
            logger.exception(
                "Execution %s (%s:%s) failed: %s",
                exec_id,
                kind,
                target_id,
                redact_string(str(exc)),
            )
            self._finalize(
                exec_id,
                ExecutionStatus.FAILED,
                error_code="EXECUTION_ERROR",
                error_message=f"{type(exc).__name__}: {redact_string(str(exc))}",
            )
        finally:
            watcher_stop.set()
            watcher.join(timeout=1.0)
            root_logger.removeHandler(log_handler)
            with self._state_lock:
                self._active_execution_id = None
                self._active_controller = None

    def _finalize(
        self,
        execution_id: str,
        target_status: ExecutionStatus,
        *,
        result: Any = None,
        error_code: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> None:
        try:
            self.store.transition_execution(
                execution_id,
                target_status,
                allowed_from=(ExecutionStatus.RUNNING, ExecutionStatus.CANCEL_REQUESTED),
                result=result,
                error_code=error_code,
                error_message=error_message,
                set_finished=True,
            )
            level = "INFO" if target_status == ExecutionStatus.COMPLETED else (
                "WARNING" if target_status == ExecutionStatus.CANCELLED else "ERROR"
            )
            msg = f"Execution finished with status '{target_status.value}'."
            if error_message:
                msg = f"{msg} {redact_string(error_message)}"
            self.store.append_execution_log(
                execution_id,
                level=level,
                layer="worker",
                message=msg,
                data={"status": target_status.value, "error_code": error_code},
            )
        except Exception as exc:
            logger.error(
                "Failed finalizing execution %s to %s: %s",
                execution_id,
                target_status.value,
                redact_string(str(exc)),
            )

    def _scheduler_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.run_scheduler_tick()
            except Exception as exc:
                logger.error("Scheduler tick error: %s", redact_string(str(exc)))
            self._stop_event.wait(self.scheduler_poll_interval_sec)

    def run_scheduler_tick(self, *, now: Optional[datetime] = None) -> int:
        """Run one leader-elected scheduler tick. Returns number of enqueued/approval actions."""
        is_leader = self.store.acquire_or_renew_lock(
            "scheduler_leader",
            self.worker_id,
            ttl_sec=max(15, int(self.scheduler_poll_interval_sec * 6)),
        )
        with self._state_lock:
            self._is_scheduler_leader = is_leader
        if not is_leader:
            return 0

        now_dt = now or datetime.now(timezone.utc)
        now_iso = now_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        due = self.store.list_due_schedules(now_iso=now_iso)
        triggered = 0

        for sch in due:
            if self._stop_event.is_set():
                break
            schedule_id = sch["schedule_id"]
            expected_next = sch["next_run_at"]
            if not expected_next:
                continue

            try:
                next_run_at = compute_next_run(
                    sch["schedule_type"],
                    interval_seconds=sch["interval_seconds"],
                    cron_expression=sch["cron_expression"],
                    after=now_dt,
                )
            except ValueError as exc:
                self.store.record_audit(
                    actor=f"schedule:{schedule_id}",
                    action="schedule.invalid_timing",
                    resource_type="schedule",
                    resource_id=schedule_id,
                    outcome="error",
                    details={"error": str(exc)},
                )
                continue

            claimed = self.store.claim_schedule_tick(
                schedule_id,
                expected_next_run_at=expected_next,
                new_last_run_at=utc_now_iso(),
                new_next_run_at=next_run_at,
            )
            if not claimed:
                continue

            wf_id = sch["workflow_id"]
            if not sch["allow_overlap"] and self.store.has_active_execution(target_id=wf_id):
                self.store.record_audit(
                    actor=f"schedule:{schedule_id}",
                    action="schedule.skipped_overlap",
                    resource_type="workflow",
                    resource_id=wf_id,
                    outcome="skipped",
                    details={"schedule_id": schedule_id, "reason": "previous execution still active"},
                )
                continue

            try:
                self.execution_service.submit_workflow(
                    wf_id,
                    sch.get("params") or {},
                    actor=f"schedule:{schedule_id}",
                    schedule_id=schedule_id,
                )
                triggered += 1
            except Exception as exc:
                self.store.record_audit(
                    actor=f"schedule:{schedule_id}",
                    action="schedule.trigger_failed",
                    resource_type="workflow",
                    resource_id=wf_id,
                    outcome="error",
                    details={"schedule_id": schedule_id, "error": redact_string(str(exc))},
                )
        return triggered
