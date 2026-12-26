"""Approval workflow service with atomic decision and audit logging."""

from __future__ import annotations

from typing import Any, Optional

from api.exceptions.errors import NotFoundError
from api.persistence.store import APIStore


class ApprovalService:
    """Manages pending approvals for sensitive agent and workflow actions."""

    def __init__(self, store: APIStore) -> None:
        self.store = store

    def list_approvals(
        self,
        *,
        status: Optional[str] = None,
        action_type: Optional[str] = None,
        agent_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        return self.store.list_approvals(
            status=status,
            action_type=action_type,
            agent_id=agent_id,
            limit=limit,
            offset=offset,
        )

    def get_approval(self, approval_id: str) -> dict[str, Any]:
        record = self.store.get_approval(approval_id)
        if record is None:
            raise NotFoundError("APPROVAL_NOT_FOUND", f"Approval '{approval_id}' does not exist.")
        return record

    def approve(
        self,
        approval_id: str,
        *,
        actor: str,
        note: str = "",
        request_id: str = "",
        client_ip: str = "",
    ) -> dict[str, Any]:
        current = self.get_approval(approval_id)
        info = current.get("supporting_info") or {}
        enqueue_spec: Optional[dict[str, Any]] = None
        if info.get("kind") and info.get("target_id"):
            enqueue_spec = {
                "kind": str(info["kind"]),
                "target_id": str(info["target_id"]),
                "params": current.get("params") or {},
                "has_side_effects": bool(info.get("has_side_effects", False)),
                "retry_of": info.get("retry_of") or current.get("retry_of"),
                "retry_count": int(info.get("retry_count", 0) or 0),
            }

        approval, execution = self.store.decide_approval_and_enqueue(
            approval_id=approval_id,
            approve=True,
            decided_by=actor,
            decision_note=note,
            enqueue_spec=enqueue_spec,
            request_id=request_id,
            client_ip=client_ip,
        )
        exec_id = execution["execution_id"] if execution else None
        return {
            "approval": approval,
            "execution_id": exec_id,
            "status_url": f"/api/v1/executions/{exec_id}" if exec_id else None,
            "message": "Approval granted and execution queued." if exec_id else "Approval granted.",
        }

    def reject(
        self,
        approval_id: str,
        *,
        actor: str,
        note: str = "",
        request_id: str = "",
        client_ip: str = "",
    ) -> dict[str, Any]:
        approval, _ = self.store.decide_approval_and_enqueue(
            approval_id=approval_id,
            approve=False,
            decided_by=actor,
            decision_note=note,
            enqueue_spec=None,
            request_id=request_id,
            client_ip=client_ip,
        )
        return {
            "approval": approval,
            "execution_id": None,
            "status_url": None,
            "message": "Approval rejected; action will not run.",
        }
