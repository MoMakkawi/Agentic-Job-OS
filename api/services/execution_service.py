"""Execution orchestration service: queueing, approval gating, cancel, and safe retry."""

from __future__ import annotations

from typing import Any, Optional

from api.exceptions.errors import ConflictError, NotFoundError, NotImplementedAPIError
from api.persistence.store import APIStore
from api.services.registry import ServiceRegistry
from api.worker.progress import build_fallback_progress
from api.worker.state_machine import ExecutionStatus
from shared.models import SearchConfig


class ExecutionService:
    """Handles submission, lifecycle transitions, cancellation, and retries."""

    def __init__(
        self,
        *,
        config: SearchConfig,
        store: APIStore,
        registry: ServiceRegistry,
        max_retries: int = 3,
        worker: Optional[Any] = None,
    ) -> None:
        self.config = config
        self.store = store
        self.registry = registry
        self.max_retries = max(0, int(max_retries))
        self.worker = worker

    def attach_worker(self, worker: Any) -> None:
        self.worker = worker

    def submit_agent(
        self,
        agent_id: str,
        raw_params: dict[str, Any],
        *,
        actor: str,
        idempotency_key: Optional[str] = None,
        request_id: str = "",
        client_ip: str = "",
    ) -> dict[str, Any]:
        spec = self.registry.get_agent(agent_id)
        if not spec.available:
            raise NotImplementedAPIError(
                "AGENT_NOT_IMPLEMENTED",
                spec.unavailable_reason or f"Agent '{agent_id}' is not available.",
            )
        params = self.registry.validate_agent_params(spec, raw_params, self.config)
        needs_approval = bool(spec.requires_approval_when and spec.requires_approval_when(params))
        has_side_effects = bool(spec.has_side_effects_when and spec.has_side_effects_when(params))

        if needs_approval:
            approval, created = self.store.create_approval(
                action_type=f"agent.{agent_id}",
                agent_id=agent_id,
                target_resource=f"agent:{agent_id}",
                proposed_operation=spec.name,
                params=params,
                supporting_info={
                    "kind": "agent",
                    "target_id": agent_id,
                    "has_side_effects": has_side_effects,
                    "reason": spec.approval_note or "Sensitive agent operation requires approval.",
                },
                requested_by=actor,
                idempotency_key=idempotency_key,
                request_id=request_id,
                client_ip=client_ip,
            )
            return {
                "status": "pending_approval",
                "execution_id": None,
                "approval_id": approval["approval_id"],
                "agent_id": agent_id,
                "workflow_id": None,
                "status_url": f"/api/v1/approvals/{approval['approval_id']}",
                "replayed": not created,
                "message": "Approval required before executing this sensitive action.",
                "created_at": approval["created_at"],
            }

        record, created = self.store.create_execution(
            kind="agent",
            target_id=agent_id,
            params=params,
            requested_by=actor,
            idempotency_key=idempotency_key,
            has_side_effects=has_side_effects,
            audit_action="agent.run_requested",
            request_id=request_id,
            client_ip=client_ip,
        )
        return {
            "status": record["status"],
            "execution_id": record["execution_id"],
            "approval_id": None,
            "agent_id": agent_id,
            "workflow_id": None,
            "status_url": f"/api/v1/executions/{record['execution_id']}",
            "replayed": not created,
            "message": None,
            "created_at": record["created_at"],
        }

    def submit_workflow(
        self,
        workflow_id: str,
        raw_params: dict[str, Any],
        *,
        actor: str,
        idempotency_key: Optional[str] = None,
        schedule_id: Optional[str] = None,
        request_id: str = "",
        client_ip: str = "",
    ) -> dict[str, Any]:
        spec = self.registry.get_workflow(workflow_id)
        if not spec.available:
            raise NotImplementedAPIError(
                "WORKFLOW_NOT_AVAILABLE",
                f"Workflow '{workflow_id}' is currently unavailable.",
            )
        params = self.registry.validate_workflow_params(spec, raw_params, self.config)
        needs_approval = bool(spec.requires_approval_when and spec.requires_approval_when(params))
        has_side_effects = bool(spec.has_side_effects_when and spec.has_side_effects_when(params))

        if needs_approval:
            approval, created = self.store.create_approval(
                action_type=f"workflow.{workflow_id}",
                agent_id=workflow_id if workflow_id in self.registry.agents else None,
                target_resource=f"workflow:{workflow_id}",
                proposed_operation=spec.name,
                params=params,
                supporting_info={
                    "kind": "workflow",
                    "target_id": workflow_id,
                    "has_side_effects": has_side_effects,
                    "schedule_id": schedule_id,
                    "reason": spec.approval_note or "Sensitive workflow requires approval.",
                },
                requested_by=actor,
                idempotency_key=idempotency_key,
                request_id=request_id,
                client_ip=client_ip,
            )
            return {
                "status": "pending_approval",
                "execution_id": None,
                "approval_id": approval["approval_id"],
                "agent_id": None,
                "workflow_id": workflow_id,
                "status_url": f"/api/v1/approvals/{approval['approval_id']}",
                "replayed": not created,
                "message": "Approval required before executing this sensitive workflow.",
                "created_at": approval["created_at"],
            }

        record, created = self.store.create_execution(
            kind="workflow",
            target_id=workflow_id,
            params=params,
            requested_by=actor,
            idempotency_key=idempotency_key,
            schedule_id=schedule_id,
            has_side_effects=has_side_effects,
            audit_action="workflow.run_requested",
            request_id=request_id,
            client_ip=client_ip,
        )
        return {
            "status": record["status"],
            "execution_id": record["execution_id"],
            "approval_id": None,
            "agent_id": None,
            "workflow_id": workflow_id,
            "status_url": f"/api/v1/executions/{record['execution_id']}",
            "replayed": not created,
            "message": None,
            "created_at": record["created_at"],
        }

    def _with_progress(self, record: dict[str, Any]) -> dict[str, Any]:
        prog: Optional[dict[str, Any]] = None
        if self.worker is not None and hasattr(self.worker, "get_progress"):
            prog = self.worker.get_progress(record["execution_id"])
        if prog is None:
            prog = build_fallback_progress(record)
        return {**record, "progress": prog}

    def get_execution(self, execution_id: str) -> dict[str, Any]:
        record = self.store.get_execution(execution_id)
        if record is None:
            raise NotFoundError("EXECUTION_NOT_FOUND", f"Execution '{execution_id}' does not exist.")
        return self._with_progress(record)

    def list_executions(
        self,
        *,
        kind: Optional[str] = None,
        target_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        items, total = self.store.list_executions(
            kind=kind,
            target_id=target_id,
            status=status,
            limit=limit,
            offset=offset,
        )
        return [self._with_progress(item) for item in items], total

    def cancel_execution(
        self,
        execution_id: str,
        *,
        actor: str,
        request_id: str = "",
        client_ip: str = "",
    ) -> tuple[dict[str, Any], int, str]:
        """Cooperatively cancel an execution. Returns `(result_payload, http_status, message)`."""
        record = self.get_execution(execution_id)
        current = ExecutionStatus(record["status"])

        if current == ExecutionStatus.QUEUED:
            updated = self.store.transition_execution(
                execution_id,
                ExecutionStatus.CANCELLED,
                allowed_from=(ExecutionStatus.QUEUED,),
                error_code="CANCELLED_BEFORE_START",
                error_message="Execution was cancelled before worker pickup.",
                set_finished=True,
                audit_actor=actor,
                audit_action="execution.cancelled",
                request_id=request_id,
                client_ip=client_ip,
            )
            self.store.append_execution_log(
                execution_id,
                level="INFO",
                layer="api",
                message=f"Execution cancelled before start by {actor}.",
            )
            return (
                {
                    "execution_id": execution_id,
                    "status": updated["status"],
                    "message": "Queued execution cancelled.",
                    "stopped": True,
                },
                200,
                "Queued execution cancelled.",
            )

        if current == ExecutionStatus.RUNNING:
            updated = self.store.transition_execution(
                execution_id,
                ExecutionStatus.CANCEL_REQUESTED,
                allowed_from=(ExecutionStatus.RUNNING,),
                audit_actor=actor,
                audit_action="execution.cancel_requested",
                request_id=request_id,
                client_ip=client_ip,
            )
            self.store.append_execution_log(
                execution_id,
                level="WARNING",
                layer="api",
                message=f"Cooperative cancellation requested by {actor}.",
            )
            if self.worker is not None:
                self.worker.request_cancel(execution_id)
            return (
                {
                    "execution_id": execution_id,
                    "status": updated["status"],
                    "message": "Cancellation requested; execution will transition to 'cancelled' once it stops.",
                    "stopped": False,
                },
                202,
                "Cancellation requested.",
            )

        if current == ExecutionStatus.CANCEL_REQUESTED:
            if self.worker is not None:
                self.worker.request_cancel(execution_id)
            return (
                {
                    "execution_id": execution_id,
                    "status": current.value,
                    "message": "Cancellation is already in progress; waiting for worker to stop.",
                    "stopped": False,
                },
                202,
                "Cancellation already requested.",
            )

        raise ConflictError(
            "INVALID_STATE_TRANSITION",
            f"Execution '{execution_id}' is already in terminal state '{current.value}' and cannot be cancelled.",
            details={"current_status": current.value},
        )

    def retry_execution(
        self,
        execution_id: str,
        *,
        actor: str,
        request_approval: bool = False,
        idempotency_key: Optional[str] = None,
        request_id: str = "",
        client_ip: str = "",
    ) -> dict[str, Any]:
        """Retry a failed/cancelled execution while guarding irreversible actions."""
        parent = self.get_execution(execution_id)
        current = ExecutionStatus(parent["status"])
        if current not in (ExecutionStatus.FAILED, ExecutionStatus.CANCELLED):
            raise ConflictError(
                "INVALID_STATE_TRANSITION",
                f"Only 'failed' or 'cancelled' executions can be retried (current: '{current.value}').",
                details={"current_status": current.value},
            )

        next_retry_count = int(parent.get("retry_count", 0)) + 1
        if next_retry_count > self.max_retries:
            raise ConflictError(
                "MAX_RETRIES_EXCEEDED",
                f"Execution '{execution_id}' has reached the maximum retry limit ({self.max_retries}).",
                details={"retry_count": parent.get("retry_count", 0), "max_retries": self.max_retries},
            )

        kind = parent["kind"]
        target_id = parent["target_id"]
        params = dict(parent.get("params") or {})
        has_side_effects = bool(parent.get("has_side_effects", False))

        if has_side_effects:
            if not request_approval:
                raise ConflictError(
                    "IRREVERSIBLE_ACTION_RETRY_BLOCKED",
                    "This execution has external/irreversible side effects and cannot be retried directly. "
                    "Submit with request_approval=true to create an admin approval request.",
                    details={"execution_id": execution_id, "target_id": target_id},
                )
            approval, _ = self.store.create_approval(
                action_type=f"retry.{kind}.{target_id}",
                agent_id=target_id if kind == "agent" else None,
                target_resource=f"execution:{execution_id}",
                proposed_operation=f"Retry {kind} '{target_id}' (attempt {next_retry_count})",
                params=params,
                supporting_info={
                    "kind": kind,
                    "target_id": target_id,
                    "has_side_effects": True,
                    "retry_of": execution_id,
                    "retry_count": next_retry_count,
                    "reason": "Explicit admin approval required to retry an execution with side effects.",
                },
                requested_by=actor,
                idempotency_key=idempotency_key,
                retry_of=execution_id,
                request_id=request_id,
                client_ip=client_ip,
            )
            return {
                "status": "pending_approval",
                "retry_of": execution_id,
                "execution_id": None,
                "approval_id": approval["approval_id"],
                "status_url": f"/api/v1/approvals/{approval['approval_id']}",
                "message": "Approval request created for retrying a side-effecting execution.",
                "created_at": approval["created_at"],
            }

        child, _ = self.store.create_execution(
            kind=kind,
            target_id=target_id,
            params=params,
            requested_by=actor,
            idempotency_key=idempotency_key,
            retry_of=execution_id,
            retry_count=next_retry_count,
            has_side_effects=False,
            audit_action="execution.retried",
            request_id=request_id,
            client_ip=client_ip,
        )
        return {
            "status": child["status"],
            "retry_of": execution_id,
            "execution_id": child["execution_id"],
            "approval_id": None,
            "status_url": f"/api/v1/executions/{child['execution_id']}",
            "message": f"Retry execution queued (attempt {next_retry_count}).",
            "created_at": child["created_at"],
        }
