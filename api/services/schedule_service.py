"""Schedule management service with workflow, cron, and overlap validation."""

from __future__ import annotations

from typing import Any, Optional

from api.exceptions.errors import BadRequestError, NotFoundError
from api.persistence.store import APIStore
from api.services.registry import ServiceRegistry
from api.worker.cron import compute_next_run, validate_cron_expression
from shared.models import SearchConfig


class ScheduleService:
    """CRUD service for persistent workflow schedules."""

    def __init__(
        self,
        *,
        config: SearchConfig,
        store: APIStore,
        registry: ServiceRegistry,
    ) -> None:
        self.config = config
        self.store = store
        self.registry = registry

    def _validate_timing(
        self,
        schedule_type: str,
        interval_seconds: Optional[int],
        cron_expression: Optional[str],
    ) -> None:
        if schedule_type == "interval":
            if interval_seconds is None or int(interval_seconds) < 60:
                raise BadRequestError(
                    "INVALID_SCHEDULE",
                    "interval_seconds must be at least 60 for interval schedules.",
                    status_code=422,
                )
            if cron_expression is not None:
                raise BadRequestError(
                    "INVALID_SCHEDULE",
                    "cron_expression must be omitted for interval schedules.",
                    status_code=422,
                )
        elif schedule_type == "cron":
            if not cron_expression:
                raise BadRequestError(
                    "INVALID_SCHEDULE",
                    "cron_expression is required for cron schedules.",
                    status_code=422,
                )
            if interval_seconds is not None:
                raise BadRequestError(
                    "INVALID_SCHEDULE",
                    "interval_seconds must be omitted for cron schedules.",
                    status_code=422,
                )
            try:
                validate_cron_expression(cron_expression)
            except ValueError as exc:
                raise BadRequestError(
                    "INVALID_CRON_EXPRESSION",
                    str(exc),
                    status_code=422,
                ) from exc
        else:
            raise BadRequestError(
                "INVALID_SCHEDULE",
                f"Unsupported schedule_type '{schedule_type}'.",
                status_code=422,
            )

    def create_schedule(
        self,
        *,
        name: str,
        workflow_id: str,
        params: dict[str, Any],
        schedule_type: str,
        interval_seconds: Optional[int],
        cron_expression: Optional[str],
        enabled: bool,
        allow_overlap: bool,
        actor: str,
        request_id: str = "",
        client_ip: str = "",
    ) -> dict[str, Any]:
        spec = self.registry.get_workflow(workflow_id)
        if not spec.supports_scheduling:
            raise BadRequestError(
                "WORKFLOW_NOT_SCHEDULABLE",
                f"Workflow '{workflow_id}' does not support scheduled execution.",
                status_code=422,
            )
        clean_params = self.registry.validate_workflow_params(spec, params, self.config)
        self._validate_timing(schedule_type, interval_seconds, cron_expression)

        eff_overlap = False if spec.force_no_overlap else bool(allow_overlap)
        next_run_at = (
            compute_next_run(
                schedule_type,
                interval_seconds=interval_seconds,
                cron_expression=cron_expression,
            )
            if enabled
            else None
        )
        return self.store.create_schedule(
            name=name,
            workflow_id=workflow_id,
            params=clean_params,
            schedule_type=schedule_type,
            interval_seconds=interval_seconds,
            cron_expression=cron_expression,
            enabled=enabled,
            allow_overlap=eff_overlap,
            next_run_at=next_run_at,
            created_by=actor,
            request_id=request_id,
            client_ip=client_ip,
        )

    def get_schedule(self, schedule_id: str) -> dict[str, Any]:
        record = self.store.get_schedule(schedule_id)
        if record is None:
            raise NotFoundError("SCHEDULE_NOT_FOUND", f"Schedule '{schedule_id}' does not exist.")
        return record

    def list_schedules(
        self,
        *,
        enabled: Optional[bool] = None,
        workflow_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        return self.store.list_schedules(
            enabled=enabled,
            workflow_id=workflow_id,
            limit=limit,
            offset=offset,
        )

    def update_schedule(
        self,
        schedule_id: str,
        updates: dict[str, Any],
        *,
        actor: str,
        request_id: str = "",
        client_ip: str = "",
    ) -> dict[str, Any]:
        current = self.get_schedule(schedule_id)
        spec = self.registry.get_workflow(current["workflow_id"])

        new_type = updates.get("schedule_type", current["schedule_type"])
        new_interval = updates.get("interval_seconds", current["interval_seconds"])
        new_cron = updates.get("cron_expression", current["cron_expression"])
        new_enabled = updates.get("enabled", current["enabled"])

        # Clear opposite field automatically if caller switches schedule_type
        if "schedule_type" in updates:
            if new_type == "interval" and "cron_expression" not in updates:
                new_cron = None
            elif new_type == "cron" and "interval_seconds" not in updates:
                new_interval = None

        self._validate_timing(new_type, new_interval, new_cron)

        clean_updates: dict[str, Any] = {}
        if "name" in updates:
            clean_updates["name"] = updates["name"]
        if "params" in updates:
            clean_updates["params"] = self.registry.validate_workflow_params(
                spec, updates["params"], self.config
            )
        if "schedule_type" in updates or "interval_seconds" in updates or "cron_expression" in updates:
            clean_updates["schedule_type"] = new_type
            clean_updates["interval_seconds"] = new_interval
            clean_updates["cron_expression"] = new_cron
        if "enabled" in updates:
            clean_updates["enabled"] = bool(new_enabled)
        if "allow_overlap" in updates:
            clean_updates["allow_overlap"] = (
                False if spec.force_no_overlap else bool(updates["allow_overlap"])
            )

        if any(k in updates for k in ("schedule_type", "interval_seconds", "cron_expression", "enabled")):
            clean_updates["next_run_at"] = (
                compute_next_run(
                    new_type,
                    interval_seconds=new_interval,
                    cron_expression=new_cron,
                )
                if new_enabled
                else None
            )

        return self.store.update_schedule(
            schedule_id,
            clean_updates,
            actor=actor,
            request_id=request_id,
            client_ip=client_ip,
        )

    def delete_schedule(
        self,
        schedule_id: str,
        *,
        actor: str,
        request_id: str = "",
        client_ip: str = "",
    ) -> dict[str, Any]:
        deleted = self.store.delete_schedule(
            schedule_id,
            actor=actor,
            request_id=request_id,
            client_ip=client_ip,
        )
        if not deleted:
            raise NotFoundError("SCHEDULE_NOT_FOUND", f"Schedule '{schedule_id}' does not exist.")
        return {"schedule_id": schedule_id, "deleted": True}
