"""Transactional SQLite repository for executions, logs, approvals, schedules, and audits."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence

from api.exceptions.errors import ConflictError, NotFoundError
from api.persistence.migrations import apply_migrations
from api.security.redaction import redact_string, redact_value
from api.worker.state_machine import (
    ACTIVE_STATES,
    ExecutionStatus,
    validate_transition,
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def compute_request_hash(kind: str, target_id: str, params: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"kind": kind, "target_id": target_id, "params": params},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _jload(raw: Any, fallback: Any) -> Any:
    if raw is None or raw == "":
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _jdumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


class APIStore:
    """Thread-safe, Windows-safe SQLite store for all API state."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.schema_version = apply_migrations(self.db_path)

    @contextmanager
    def _conn(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        """Short-lived WAL connection guaranteed closed on exit (Windows safe)."""
        with self._lock:
            isolation = None if immediate else ""
            with closing(
                sqlite3.connect(str(self.db_path), isolation_level=isolation, timeout=10.0)
            ) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA busy_timeout = 5000")
                conn.execute("PRAGMA foreign_keys = ON")
                if immediate:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        yield conn
                        conn.execute("COMMIT")
                    except Exception:
                        conn.execute("ROLLBACK")
                        raise
                else:
                    try:
                        yield conn
                        conn.commit()
                    except Exception:
                        conn.rollback()
                        raise

    def ping(self) -> dict[str, Any]:
        """Verify DB connectivity and return WAL/schema metadata."""
        with self._conn() as conn:
            conn.execute("SELECT 1").fetchone()
            mode_row = conn.execute("PRAGMA journal_mode").fetchone()
            ver_row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS ver FROM api_schema_migrations"
            ).fetchone()
        return {
            "connected": True,
            "journal_mode": str(mode_row[0]).lower() if mode_row else "unknown",
            "schema_version": int(ver_row["ver"]) if ver_row else 0,
        }

    # ------------------------------------------------------------------ Row decoders

    @staticmethod
    def _decode_execution(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "execution_id": str(row["execution_id"]),
            "kind": str(row["kind"]),
            "target_id": str(row["target_id"]),
            "status": str(row["status"]),
            "params": _jload(row["params_json"], {}),
            "result": _jload(row["result_json"], None) if row["result_json"] is not None else None,
            "error_code": str(row["error_code"] or "") or None,
            "error_message": str(row["error_message"] or "") or None,
            "idempotency_key": row["idempotency_key"],
            "requested_by": str(row["requested_by"] or ""),
            "approval_id": row["approval_id"],
            "schedule_id": row["schedule_id"],
            "retry_of": row["retry_of"],
            "retry_count": int(row["retry_count"] or 0),
            "has_side_effects": bool(row["has_side_effects"]),
            "worker_id": str(row["worker_id"] or "") or None,
            "created_at": str(row["created_at"]),
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "updated_at": str(row["updated_at"]),
        }

    @staticmethod
    def _decode_approval(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "approval_id": str(row["approval_id"]),
            "action_type": str(row["action_type"]),
            "agent_id": str(row["agent_id"] or "") or None,
            "target_resource": str(row["target_resource"]),
            "proposed_operation": str(row["proposed_operation"]),
            "params": _jload(row["params_json"], {}),
            "supporting_info": _jload(row["supporting_info_json"], {}),
            "status": str(row["status"]),
            "requested_by": str(row["requested_by"] or ""),
            "execution_id": row["execution_id"],
            "retry_of": row["retry_of"],
            "decided_by": str(row["decided_by"] or "") or None,
            "decision_note": str(row["decision_note"] or "") or None,
            "created_at": str(row["created_at"]),
            "decided_at": row["decided_at"],
            "updated_at": str(row["updated_at"]),
        }

    @staticmethod
    def _decode_schedule(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "schedule_id": str(row["schedule_id"]),
            "name": str(row["name"]),
            "workflow_id": str(row["workflow_id"]),
            "params": _jload(row["params_json"], {}),
            "schedule_type": str(row["schedule_type"]),
            "interval_seconds": row["interval_seconds"],
            "cron_expression": row["cron_expression"],
            "enabled": bool(row["enabled"]),
            "allow_overlap": bool(row["allow_overlap"]),
            "last_run_at": row["last_run_at"],
            "next_run_at": row["next_run_at"],
            "created_by": str(row["created_by"] or ""),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    @staticmethod
    def _decode_exec_log(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": f"exec_log_{row['id']}",
            "source": "execution",
            "execution_id": str(row["execution_id"]),
            "ts": str(row["ts"]),
            "level": str(row["level"]),
            "layer": str(row["layer"] or "api"),
            "message": redact_string(str(row["message"])),
            "data": redact_value(_jload(row["data_json"], {})),
        }

    @staticmethod
    def _decode_audit_log(row: sqlite3.Row) -> dict[str, Any]:
        details = redact_value(_jload(row["details_json"], {}))
        outcome = str(row["outcome"])
        level = "WARNING" if outcome in ("denied", "blocked", "skipped") else ("ERROR" if outcome == "error" else "INFO")
        return {
            "id": f"audit_{row['id']}",
            "source": "audit",
            "execution_id": details.get("execution_id") if isinstance(details, dict) else None,
            "ts": str(row["ts"]),
            "level": level,
            "layer": "audit",
            "message": redact_string(
                f"{row['actor']} {row['action']} {row['resource_type']}:{row['resource_id']} -> {outcome}"
            ),
            "data": {
                "actor": str(row["actor"]),
                "action": str(row["action"]),
                "resource_type": str(row["resource_type"]),
                "resource_id": str(row["resource_id"]),
                "outcome": outcome,
                "request_id": str(row["request_id"] or ""),
                "client_ip": str(row["client_ip"] or ""),
                **(details if isinstance(details, dict) else {}),
            },
        }

    # ------------------------------------------------------------------ Executions

    def create_execution(
        self,
        *,
        kind: str,
        target_id: str,
        params: dict[str, Any],
        requested_by: str,
        idempotency_key: Optional[str] = None,
        approval_id: Optional[str] = None,
        schedule_id: Optional[str] = None,
        retry_of: Optional[str] = None,
        retry_count: int = 0,
        has_side_effects: bool = False,
        audit_action: Optional[str] = None,
        request_id: str = "",
        client_ip: str = "",
    ) -> tuple[dict[str, Any], bool]:
        """Insert a queued execution with optional idempotency replay.

        Returns `(record, created)` where `created=False` means an existing execution
        matched the same `(kind, target_id, idempotency_key)` and `request_hash`.
        """
        clean_key = (idempotency_key or "").strip() or None
        req_hash = compute_request_hash(kind, target_id, params)
        now = utc_now_iso()
        exec_id = _new_id("exec")
        safe_params = redact_value(params)

        with self._conn(immediate=True) as conn:
            if clean_key:
                existing = conn.execute(
                    """
                    SELECT * FROM api_executions
                    WHERE kind = ? AND target_id = ? AND idempotency_key = ?
                    """,
                    (kind, target_id, clean_key),
                ).fetchone()
                if existing is not None:
                    if str(existing["request_hash"]) != req_hash:
                        raise ConflictError(
                            "IDEMPOTENCY_KEY_REUSED",
                            "Idempotency-Key was already used with different request parameters.",
                            details={"existing_execution_id": str(existing["execution_id"])},
                        )
                    return self._decode_execution(existing), False

            conn.execute(
                """
                INSERT INTO api_executions (
                    execution_id, kind, target_id, status, params_json,
                    idempotency_key, request_hash, requested_by, approval_id,
                    schedule_id, retry_of, retry_count, has_side_effects,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    exec_id,
                    kind,
                    target_id,
                    ExecutionStatus.QUEUED.value,
                    _jdumps(safe_params),
                    clean_key,
                    req_hash,
                    requested_by,
                    approval_id,
                    schedule_id,
                    retry_of,
                    int(retry_count),
                    1 if has_side_effects else 0,
                    now,
                    now,
                ),
            )
            if audit_action:
                self._insert_audit(
                    conn,
                    actor=requested_by,
                    action=audit_action,
                    resource_type="execution",
                    resource_id=exec_id,
                    outcome="queued",
                    request_id=request_id,
                    client_ip=client_ip,
                    details={
                        "kind": kind,
                        "target_id": target_id,
                        "execution_id": exec_id,
                        "retry_of": retry_of,
                        "schedule_id": schedule_id,
                        "approval_id": approval_id,
                    },
                )
            row = conn.execute(
                "SELECT * FROM api_executions WHERE execution_id = ?", (exec_id,)
            ).fetchone()
            assert row is not None
            return self._decode_execution(row), True

    def get_execution(self, execution_id: str) -> Optional[dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM api_executions WHERE execution_id = ?", (execution_id,)
            ).fetchone()
        return self._decode_execution(row) if row is not None else None

    def list_executions(
        self,
        *,
        kind: Optional[str] = None,
        target_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        clauses: list[str] = []
        params: list[Any] = []
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if target_id:
            clauses.append("target_id = ?")
            params.append(target_id)
        if status:
            clauses.append("status = ?")
            params.append(status.strip().lower())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self._conn() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM api_executions {where}", params
            ).fetchone()
            total = int(total_row["cnt"]) if total_row else 0
            rows = conn.execute(
                f"SELECT * FROM api_executions {where} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                [*params, max(1, int(limit)), max(0, int(offset))],
            ).fetchall()
        return [self._decode_execution(r) for r in rows], total

    def claim_next_queued_execution(self, worker_id: str) -> Optional[dict[str, Any]]:
        """Atomically claim the oldest queued execution and transition it to `running`."""
        now = utc_now_iso()
        with self._conn(immediate=True) as conn:
            row = conn.execute(
                """
                SELECT execution_id FROM api_executions
                WHERE status = ?
                ORDER BY created_at ASC, rowid ASC
                LIMIT 1
                """,
                (ExecutionStatus.QUEUED.value,),
            ).fetchone()
            if row is None:
                return None
            exec_id = str(row["execution_id"])
            cur = conn.execute(
                """
                UPDATE api_executions
                SET status = ?, worker_id = ?, started_at = ?, updated_at = ?
                WHERE execution_id = ? AND status = ?
                """,
                (
                    ExecutionStatus.RUNNING.value,
                    worker_id,
                    now,
                    now,
                    exec_id,
                    ExecutionStatus.QUEUED.value,
                ),
            )
            if cur.rowcount == 0:
                return None
            claimed = conn.execute(
                "SELECT * FROM api_executions WHERE execution_id = ?", (exec_id,)
            ).fetchone()
            return self._decode_execution(claimed) if claimed is not None else None

    def transition_execution(
        self,
        execution_id: str,
        target_status: ExecutionStatus,
        *,
        allowed_from: Optional[Sequence[ExecutionStatus]] = None,
        result: Any = None,
        error_code: Optional[str] = None,
        error_message: Optional[str] = None,
        set_finished: bool = False,
        audit_actor: Optional[str] = None,
        audit_action: Optional[str] = None,
        request_id: str = "",
        client_ip: str = "",
    ) -> dict[str, Any]:
        """Validate and atomically apply an execution state transition."""
        now = utc_now_iso()
        with self._conn(immediate=True) as conn:
            row = conn.execute(
                "SELECT * FROM api_executions WHERE execution_id = ?", (execution_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError("EXECUTION_NOT_FOUND", f"Execution '{execution_id}' does not exist.")
            current = ExecutionStatus(str(row["status"]))
            validate_transition(current, target_status)
            if allowed_from is not None and current not in allowed_from:
                raise ConflictError(
                    "INVALID_STATE_TRANSITION",
                    f"Cannot transition execution from '{current.value}' to '{target_status.value}'.",
                    details={"current_status": current.value, "target_status": target_status.value},
                )

            sets = ["status = ?", "updated_at = ?"]
            vals: list[Any] = [target_status.value, now]
            if result is not None:
                sets.append("result_json = ?")
                vals.append(_jdumps(redact_value(result)))
            if error_code is not None:
                sets.append("error_code = ?")
                vals.append(str(error_code))
            if error_message is not None:
                sets.append("error_message = ?")
                vals.append(redact_string(str(error_message))[:2000])
            if set_finished:
                sets.append("finished_at = ?")
                vals.append(now)

            vals.extend([execution_id, current.value])
            cur = conn.execute(
                f"UPDATE api_executions SET {', '.join(sets)} WHERE execution_id = ? AND status = ?",
                vals,
            )
            if cur.rowcount == 0:
                raise ConflictError(
                    "STATE_TRANSITION_CONFLICT",
                    "Execution state changed concurrently; retry your request.",
                )
            if audit_actor and audit_action:
                self._insert_audit(
                    conn,
                    actor=audit_actor,
                    action=audit_action,
                    resource_type="execution",
                    resource_id=execution_id,
                    outcome=target_status.value,
                    request_id=request_id,
                    client_ip=client_ip,
                    details={
                        "execution_id": execution_id,
                        "from_status": current.value,
                        "to_status": target_status.value,
                    },
                )
            updated = conn.execute(
                "SELECT * FROM api_executions WHERE execution_id = ?", (execution_id,)
            ).fetchone()
            assert updated is not None
            return self._decode_execution(updated)

    def recover_stale_executions(self, reason: str = "Worker restarted while execution was in flight.") -> dict[str, int]:
        """Recover executions left in non-queued active states after a crash/restart."""
        now = utc_now_iso()
        with self._conn(immediate=True) as conn:
            cur_running = conn.execute(
                """
                UPDATE api_executions
                SET status = ?, error_code = 'WORKER_RESTARTED', error_message = ?, finished_at = ?, updated_at = ?
                WHERE status = ?
                """,
                (
                    ExecutionStatus.FAILED.value,
                    redact_string(reason),
                    now,
                    now,
                    ExecutionStatus.RUNNING.value,
                ),
            )
            cur_cancel = conn.execute(
                """
                UPDATE api_executions
                SET status = ?, error_code = 'CANCELLED_ON_RESTART', error_message = ?, finished_at = ?, updated_at = ?
                WHERE status = ?
                """,
                (
                    ExecutionStatus.CANCELLED.value,
                    redact_string("Execution marked cancelled after worker restart."),
                    now,
                    now,
                    ExecutionStatus.CANCEL_REQUESTED.value,
                ),
            )
            return {
                "failed": int(cur_running.rowcount or 0),
                "cancelled": int(cur_cancel.rowcount or 0),
            }

    def count_executions_by_status(self) -> dict[str, int]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM api_executions GROUP BY status"
            ).fetchall()
        return {str(r["status"]): int(r["cnt"]) for r in rows}

    def has_active_execution(
        self,
        *,
        target_id: Optional[str] = None,
        schedule_id: Optional[str] = None,
    ) -> bool:
        states = tuple(s.value for s in ACTIVE_STATES)
        placeholders = ",".join("?" for _ in states)
        clauses = [f"status IN ({placeholders})"]
        params: list[Any] = list(states)
        if target_id:
            clauses.append("target_id = ?")
            params.append(target_id)
        if schedule_id:
            clauses.append("schedule_id = ?")
            params.append(schedule_id)
        with self._conn() as conn:
            row = conn.execute(
                f"SELECT 1 FROM api_executions WHERE {' AND '.join(clauses)} LIMIT 1",
                params,
            ).fetchone()
        return row is not None

    # ------------------------------------------------------------------ Execution logs

    def append_execution_log(
        self,
        execution_id: str,
        *,
        level: str = "INFO",
        layer: str = "api",
        message: str,
        data: Optional[dict[str, Any]] = None,
        ts: Optional[str] = None,
    ) -> None:
        safe_msg = redact_string(str(message or ""))[:4000]
        safe_data = redact_value(data or {})
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO api_execution_logs (execution_id, ts, level, layer, message, data_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    execution_id,
                    ts or utc_now_iso(),
                    str(level or "INFO").upper(),
                    str(layer or "api"),
                    safe_msg,
                    _jdumps(safe_data),
                ),
            )

    def list_execution_logs(
        self,
        *,
        execution_id: Optional[str] = None,
        level: Optional[str] = None,
        layer: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        ascending: bool = True,
    ) -> tuple[list[dict[str, Any]], int]:
        clauses: list[str] = []
        params: list[Any] = []
        if execution_id:
            clauses.append("execution_id = ?")
            params.append(execution_id)
        if level:
            clauses.append("UPPER(level) = ?")
            params.append(level.strip().upper())
        if layer:
            clauses.append("LOWER(layer) = ?")
            params.append(layer.strip().lower())
        if since:
            clauses.append("ts >= ?")
            params.append(since)
        if until:
            clauses.append("ts <= ?")
            params.append(until)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order = "ASC" if ascending else "DESC"

        with self._conn() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM api_execution_logs {where}", params
            ).fetchone()
            total = int(total_row["cnt"]) if total_row else 0
            rows = conn.execute(
                f"SELECT * FROM api_execution_logs {where} ORDER BY ts {order}, id {order} LIMIT ? OFFSET ?",
                [*params, max(1, int(limit)), max(0, int(offset))],
            ).fetchall()
        return [self._decode_exec_log(r) for r in rows], total

    # ------------------------------------------------------------------ Approvals

    def create_approval(
        self,
        *,
        action_type: str,
        target_resource: str,
        proposed_operation: str,
        params: dict[str, Any],
        requested_by: str,
        agent_id: Optional[str] = None,
        supporting_info: Optional[dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
        retry_of: Optional[str] = None,
        request_id: str = "",
        client_ip: str = "",
    ) -> tuple[dict[str, Any], bool]:
        clean_key = (idempotency_key or "").strip() or None
        req_hash = compute_request_hash(action_type, target_resource, params)
        now = utc_now_iso()
        approval_id = _new_id("apr")
        safe_params = redact_value(params)
        safe_support = redact_value(supporting_info or {})

        with self._conn(immediate=True) as conn:
            if clean_key:
                existing = conn.execute(
                    "SELECT * FROM api_approvals WHERE action_type = ? AND idempotency_key = ?",
                    (action_type, clean_key),
                ).fetchone()
                if existing is not None:
                    if str(existing["request_hash"]) != req_hash:
                        raise ConflictError(
                            "IDEMPOTENCY_KEY_REUSED",
                            "Idempotency-Key was already used with different approval parameters.",
                            details={"existing_approval_id": str(existing["approval_id"])},
                        )
                    return self._decode_approval(existing), False

            conn.execute(
                """
                INSERT INTO api_approvals (
                    approval_id, action_type, agent_id, target_resource,
                    proposed_operation, params_json, supporting_info_json,
                    status, idempotency_key, request_hash, requested_by,
                    retry_of, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?)
                """,
                (
                    approval_id,
                    action_type,
                    agent_id or "",
                    target_resource,
                    proposed_operation,
                    _jdumps(safe_params),
                    _jdumps(safe_support),
                    clean_key,
                    req_hash,
                    requested_by,
                    retry_of,
                    now,
                    now,
                ),
            )
            self._insert_audit(
                conn,
                actor=requested_by,
                action="approval.requested",
                resource_type="approval",
                resource_id=approval_id,
                outcome="pending",
                request_id=request_id,
                client_ip=client_ip,
                details={
                    "action_type": action_type,
                    "target_resource": target_resource,
                    "agent_id": agent_id,
                    "retry_of": retry_of,
                },
            )
            row = conn.execute(
                "SELECT * FROM api_approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
            assert row is not None
            return self._decode_approval(row), True

    def get_approval(self, approval_id: str) -> Optional[dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM api_approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
        return self._decode_approval(row) if row is not None else None

    def list_approvals(
        self,
        *,
        status: Optional[str] = None,
        action_type: Optional[str] = None,
        agent_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status.strip().lower())
        if action_type:
            clauses.append("action_type = ?")
            params.append(action_type.strip())
        if agent_id:
            clauses.append("agent_id = ?")
            params.append(agent_id.strip())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self._conn() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM api_approvals {where}", params
            ).fetchone()
            total = int(total_row["cnt"]) if total_row else 0
            rows = conn.execute(
                f"SELECT * FROM api_approvals {where} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                [*params, max(1, int(limit)), max(0, int(offset))],
            ).fetchall()
        return [self._decode_approval(r) for r in rows], total

    def decide_approval_and_enqueue(
        self,
        *,
        approval_id: str,
        approve: bool,
        decided_by: str,
        decision_note: str = "",
        enqueue_spec: Optional[dict[str, Any]] = None,
        request_id: str = "",
        client_ip: str = "",
    ) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
        """Atomically approve/reject an approval, enqueue execution if approved, and audit."""
        now = utc_now_iso()
        new_status = "approved" if approve else "rejected"

        with self._conn(immediate=True) as conn:
            row = conn.execute(
                "SELECT * FROM api_approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError("APPROVAL_NOT_FOUND", f"Approval '{approval_id}' does not exist.")
            if str(row["status"]) != "pending":
                raise ConflictError(
                    "APPROVAL_ALREADY_DECIDED",
                    f"Approval '{approval_id}' has already been {row['status']}.",
                    details={"status": str(row["status"]), "decided_at": row["decided_at"]},
                )

            cur = conn.execute(
                """
                UPDATE api_approvals
                SET status = ?, decided_by = ?, decision_note = ?, decided_at = ?, updated_at = ?
                WHERE approval_id = ? AND status = 'pending'
                """,
                (new_status, decided_by, decision_note[:1000], now, now, approval_id),
            )
            if cur.rowcount == 0:
                raise ConflictError(
                    "APPROVAL_ALREADY_DECIDED",
                    f"Approval '{approval_id}' was already decided concurrently.",
                )

            execution_record: Optional[dict[str, Any]] = None
            exec_id: Optional[str] = None
            if approve and enqueue_spec is not None:
                exec_id = _new_id("exec")
                kind = str(enqueue_spec["kind"])
                target_id = str(enqueue_spec["target_id"])
                params = redact_value(enqueue_spec.get("params") or {})
                has_side_effects = bool(enqueue_spec.get("has_side_effects", False))
                retry_of = enqueue_spec.get("retry_of")
                retry_count = int(enqueue_spec.get("retry_count", 0))
                req_hash = compute_request_hash(kind, target_id, params)

                conn.execute(
                    """
                    INSERT INTO api_executions (
                        execution_id, kind, target_id, status, params_json,
                        request_hash, requested_by, approval_id, retry_of,
                        retry_count, has_side_effects, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        exec_id,
                        kind,
                        target_id,
                        ExecutionStatus.QUEUED.value,
                        _jdumps(params),
                        req_hash,
                        str(row["requested_by"] or decided_by),
                        approval_id,
                        retry_of,
                        retry_count,
                        1 if has_side_effects else 0,
                        now,
                        now,
                    ),
                )
                conn.execute(
                    "UPDATE api_approvals SET execution_id = ?, updated_at = ? WHERE approval_id = ?",
                    (exec_id, now, approval_id),
                )
                exec_row = conn.execute(
                    "SELECT * FROM api_executions WHERE execution_id = ?", (exec_id,)
                ).fetchone()
                if exec_row is not None:
                    execution_record = self._decode_execution(exec_row)

            self._insert_audit(
                conn,
                actor=decided_by,
                action=f"approval.{new_status}",
                resource_type="approval",
                resource_id=approval_id,
                outcome=new_status,
                request_id=request_id,
                client_ip=client_ip,
                details={
                    "approval_id": approval_id,
                    "action_type": str(row["action_type"]),
                    "target_resource": str(row["target_resource"]),
                    "execution_id": exec_id,
                    "note": decision_note[:300] if decision_note else "",
                },
            )

            updated_apr = conn.execute(
                "SELECT * FROM api_approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
            assert updated_apr is not None
            return self._decode_approval(updated_apr), execution_record

    def count_approvals_by_status(self) -> dict[str, int]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM api_approvals GROUP BY status"
            ).fetchall()
        return {str(r["status"]): int(r["cnt"]) for r in rows}

    # ------------------------------------------------------------------ Schedules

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
        next_run_at: Optional[str],
        created_by: str,
        request_id: str = "",
        client_ip: str = "",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        schedule_id = _new_id("sch")
        safe_params = redact_value(params)

        with self._conn(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO api_schedules (
                    schedule_id, name, workflow_id, params_json, schedule_type,
                    interval_seconds, cron_expression, enabled, allow_overlap,
                    next_run_at, created_by, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    schedule_id,
                    name.strip(),
                    workflow_id.strip(),
                    _jdumps(safe_params),
                    schedule_type,
                    interval_seconds,
                    cron_expression,
                    1 if enabled else 0,
                    1 if allow_overlap else 0,
                    next_run_at,
                    created_by,
                    now,
                    now,
                ),
            )
            self._insert_audit(
                conn,
                actor=created_by,
                action="schedule.created",
                resource_type="schedule",
                resource_id=schedule_id,
                outcome="created",
                request_id=request_id,
                client_ip=client_ip,
                details={"workflow_id": workflow_id, "schedule_type": schedule_type, "enabled": enabled},
            )
            row = conn.execute(
                "SELECT * FROM api_schedules WHERE schedule_id = ?", (schedule_id,)
            ).fetchone()
            assert row is not None
            return self._decode_schedule(row)

    def get_schedule(self, schedule_id: str) -> Optional[dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM api_schedules WHERE schedule_id = ?", (schedule_id,)
            ).fetchone()
        return self._decode_schedule(row) if row is not None else None

    def list_schedules(
        self,
        *,
        enabled: Optional[bool] = None,
        workflow_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        clauses: list[str] = []
        params: list[Any] = []
        if enabled is not None:
            clauses.append("enabled = ?")
            params.append(1 if enabled else 0)
        if workflow_id:
            clauses.append("workflow_id = ?")
            params.append(workflow_id.strip())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self._conn() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM api_schedules {where}", params
            ).fetchone()
            total = int(total_row["cnt"]) if total_row else 0
            rows = conn.execute(
                f"SELECT * FROM api_schedules {where} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                [*params, max(1, int(limit)), max(0, int(offset))],
            ).fetchall()
        return [self._decode_schedule(r) for r in rows], total

    def update_schedule(
        self,
        schedule_id: str,
        updates: dict[str, Any],
        *,
        actor: str = "",
        request_id: str = "",
        client_ip: str = "",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        col_map = {
            "name": ("name", lambda v: str(v).strip()),
            "params": ("params_json", lambda v: _jdumps(redact_value(v))),
            "schedule_type": ("schedule_type", str),
            "interval_seconds": ("interval_seconds", lambda v: int(v) if v is not None else None),
            "cron_expression": ("cron_expression", lambda v: str(v).strip() if v is not None else None),
            "enabled": ("enabled", lambda v: 1 if v else 0),
            "allow_overlap": ("allow_overlap", lambda v: 1 if v else 0),
            "next_run_at": ("next_run_at", lambda v: v),
        }
        sets: list[str] = ["updated_at = ?"]
        vals: list[Any] = [now]
        for key, raw_val in updates.items():
            if key in col_map:
                col, converter = col_map[key]
                sets.append(f"{col} = ?")
                vals.append(converter(raw_val))

        with self._conn(immediate=True) as conn:
            exists = conn.execute(
                "SELECT 1 FROM api_schedules WHERE schedule_id = ?", (schedule_id,)
            ).fetchone()
            if exists is None:
                raise NotFoundError("SCHEDULE_NOT_FOUND", f"Schedule '{schedule_id}' does not exist.")
            vals.append(schedule_id)
            conn.execute(f"UPDATE api_schedules SET {', '.join(sets)} WHERE schedule_id = ?", vals)
            if actor:
                self._insert_audit(
                    conn,
                    actor=actor,
                    action="schedule.updated",
                    resource_type="schedule",
                    resource_id=schedule_id,
                    outcome="updated",
                    request_id=request_id,
                    client_ip=client_ip,
                    details={"fields": sorted(updates.keys())},
                )
            row = conn.execute(
                "SELECT * FROM api_schedules WHERE schedule_id = ?", (schedule_id,)
            ).fetchone()
            assert row is not None
            return self._decode_schedule(row)

    def delete_schedule(
        self,
        schedule_id: str,
        *,
        actor: str = "",
        request_id: str = "",
        client_ip: str = "",
    ) -> bool:
        with self._conn(immediate=True) as conn:
            cur = conn.execute("DELETE FROM api_schedules WHERE schedule_id = ?", (schedule_id,))
            if cur.rowcount == 0:
                return False
            if actor:
                self._insert_audit(
                    conn,
                    actor=actor,
                    action="schedule.deleted",
                    resource_type="schedule",
                    resource_id=schedule_id,
                    outcome="deleted",
                    request_id=request_id,
                    client_ip=client_ip,
                )
            return True

    def list_due_schedules(self, now_iso: Optional[str] = None) -> list[dict[str, Any]]:
        cutoff = now_iso or utc_now_iso()
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM api_schedules
                WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ?
                ORDER BY next_run_at ASC
                """,
                (cutoff,),
            ).fetchall()
        return [self._decode_schedule(r) for r in rows]

    def claim_schedule_tick(
        self,
        schedule_id: str,
        *,
        expected_next_run_at: str,
        new_last_run_at: str,
        new_next_run_at: str,
    ) -> bool:
        """Atomically advance a schedule's next_run_at to guarantee single firing across processes."""
        now = utc_now_iso()
        with self._conn(immediate=True) as conn:
            cur = conn.execute(
                """
                UPDATE api_schedules
                SET last_run_at = ?, next_run_at = ?, updated_at = ?
                WHERE schedule_id = ? AND enabled = 1 AND next_run_at = ?
                """,
                (new_last_run_at, new_next_run_at, now, schedule_id, expected_next_run_at),
            )
            return int(cur.rowcount or 0) > 0

    def count_schedules(self) -> dict[str, int]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS total, COALESCE(SUM(enabled), 0) AS active FROM api_schedules"
            ).fetchone()
        return {
            "total": int(row["total"]) if row else 0,
            "enabled": int(row["active"]) if row else 0,
        }

    # ------------------------------------------------------------------ Scheduler leader lock

    def acquire_or_renew_lock(self, lock_name: str, owner_id: str, *, ttl_sec: int = 30) -> bool:
        """Acquire a lease-based distributed SQLite lock or renew if already owned."""
        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        now_iso = now_dt.isoformat().replace("+00:00", "Z")
        expires_iso = (now_dt + timedelta(seconds=max(5, int(ttl_sec)))).isoformat().replace("+00:00", "Z")

        with self._conn(immediate=True) as conn:
            row = conn.execute(
                "SELECT owner_id, expires_at FROM api_scheduler_locks WHERE lock_name = ?",
                (lock_name,),
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO api_scheduler_locks (lock_name, owner_id, expires_at, updated_at) VALUES (?, ?, ?, ?)",
                    (lock_name, owner_id, expires_iso, now_iso),
                )
                return True
            if str(row["owner_id"]) == owner_id or str(row["expires_at"]) <= now_iso:
                conn.execute(
                    "UPDATE api_scheduler_locks SET owner_id = ?, expires_at = ?, updated_at = ? WHERE lock_name = ?",
                    (owner_id, expires_iso, now_iso, lock_name),
                )
                return True
            return False

    def release_lock(self, lock_name: str, owner_id: str) -> None:
        with self._conn(immediate=True) as conn:
            conn.execute(
                "DELETE FROM api_scheduler_locks WHERE lock_name = ? AND owner_id = ?",
                (lock_name, owner_id),
            )

    # ------------------------------------------------------------------ Audit logs

    @staticmethod
    def _insert_audit(
        conn: sqlite3.Connection,
        *,
        actor: str,
        action: str,
        resource_type: str,
        resource_id: str,
        outcome: str,
        request_id: str = "",
        client_ip: str = "",
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO api_audit_logs (
                ts, actor, action, resource_type, resource_id,
                outcome, request_id, client_ip, details_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                utc_now_iso(),
                redact_string(str(actor or "anonymous")),
                redact_string(str(action)),
                str(resource_type),
                str(resource_id),
                str(outcome),
                str(request_id or ""),
                str(client_ip or ""),
                _jdumps(redact_value(details or {})),
            ),
        )

    def record_audit(
        self,
        *,
        actor: str,
        action: str,
        resource_type: str,
        resource_id: str,
        outcome: str,
        request_id: str = "",
        client_ip: str = "",
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        with self._conn() as conn:
            self._insert_audit(
                conn,
                actor=actor,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                outcome=outcome,
                request_id=request_id,
                client_ip=client_ip,
                details=details,
            )

    def list_audit_logs(
        self,
        *,
        since: Optional[str] = None,
        until: Optional[str] = None,
        level: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        clauses: list[str] = []
        params: list[Any] = []
        if since:
            clauses.append("ts >= ?")
            params.append(since)
        if until:
            clauses.append("ts <= ?")
            params.append(until)
        if level:
            lv = level.strip().upper()
            if lv == "WARNING":
                clauses.append("outcome IN ('denied', 'blocked', 'skipped')")
            elif lv == "ERROR":
                clauses.append("outcome = 'error'")
            elif lv == "INFO":
                clauses.append("outcome NOT IN ('denied', 'blocked', 'skipped', 'error')")
            else:
                # No audit records exist for DEBUG/CRITICAL
                return [], 0
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._conn() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM api_audit_logs {where}", params
            ).fetchone()
            total = int(total_row["cnt"]) if total_row else 0
            rows = conn.execute(
                f"SELECT * FROM api_audit_logs {where} ORDER BY ts DESC, id DESC LIMIT ? OFFSET ?",
                [*params, max(1, int(limit)), max(0, int(offset))],
            ).fetchall()
        return [self._decode_audit_log(r) for r in rows], total

    # ------------------------------------------------------------------ Outreach status

    def get_outreach_statuses(self) -> dict[str, dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM api_outreach_status").fetchall()
        return {
            str(r["target_key"]): {
                "target_key": str(r["target_key"]),
                "company": str(r["company"] or ""),
                "recipient_email": str(r["recipient_email"] or ""),
                "status": str(r["status"] or ""),
                "sent_ref": str(r["sent_ref"] or ""),
                "updated_at": str(r["updated_at"] or ""),
            }
            for r in rows
        }

    def upsert_outreach_status(
        self,
        *,
        target_key: str,
        company: str,
        recipient_email: str,
        status: str,
        sent_ref: str = "",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO api_outreach_status (target_key, company, recipient_email, status, sent_ref, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(target_key) DO UPDATE SET
                    company = excluded.company,
                    recipient_email = excluded.recipient_email,
                    status = excluded.status,
                    sent_ref = excluded.sent_ref,
                    updated_at = excluded.updated_at
                """,
                (target_key, company, recipient_email, status, sent_ref, now),
            )
        return {
            "target_key": target_key,
            "company": company,
            "recipient_email": recipient_email,
            "status": status,
            "sent_ref": sent_ref,
            "updated_at": now,
        }

    def delete_outreach_status(self, target_key: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM api_outreach_status WHERE target_key = ?", (target_key,))
