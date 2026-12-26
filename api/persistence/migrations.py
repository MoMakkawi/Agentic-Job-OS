"""Idempotent versioned SQLite schema migrations for the REST API layer.

All new tables use the `api_` prefix so existing `data/jobs.db` tables remain untouched.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


MIGRATIONS: list[tuple[int, str, list[str]]] = [
    (
        1,
        "create_api_core_tables",
        [
            """
            CREATE TABLE IF NOT EXISTS api_executions (
                execution_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                target_id TEXT NOT NULL,
                status TEXT NOT NULL,
                params_json TEXT NOT NULL DEFAULT '{}',
                result_json TEXT,
                error_code TEXT NOT NULL DEFAULT '',
                error_message TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT,
                request_hash TEXT NOT NULL DEFAULT '',
                requested_by TEXT NOT NULL DEFAULT '',
                approval_id TEXT,
                schedule_id TEXT,
                retry_of TEXT,
                retry_count INTEGER NOT NULL DEFAULT 0,
                has_side_effects INTEGER NOT NULL DEFAULT 0,
                worker_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_api_exec_status_created ON api_executions(status, created_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_api_exec_kind_target ON api_executions(kind, target_id, created_at DESC)",
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_api_exec_idempotency
            ON api_executions(kind, target_id, idempotency_key)
            WHERE idempotency_key IS NOT NULL
            """,
            """
            CREATE TABLE IF NOT EXISTS api_execution_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                execution_id TEXT NOT NULL,
                ts TEXT NOT NULL,
                level TEXT NOT NULL,
                layer TEXT NOT NULL DEFAULT 'api',
                message TEXT NOT NULL,
                data_json TEXT NOT NULL DEFAULT '{}',
                FOREIGN KEY (execution_id) REFERENCES api_executions(execution_id) ON DELETE CASCADE
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_api_exec_logs_exec_id ON api_execution_logs(execution_id, id ASC)",
            "CREATE INDEX IF NOT EXISTS idx_api_exec_logs_ts_level ON api_execution_logs(ts DESC, level)",
            """
            CREATE TABLE IF NOT EXISTS api_approvals (
                approval_id TEXT PRIMARY KEY,
                action_type TEXT NOT NULL,
                agent_id TEXT NOT NULL DEFAULT '',
                target_resource TEXT NOT NULL,
                proposed_operation TEXT NOT NULL,
                params_json TEXT NOT NULL DEFAULT '{}',
                supporting_info_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'pending',
                idempotency_key TEXT,
                request_hash TEXT NOT NULL DEFAULT '',
                requested_by TEXT NOT NULL DEFAULT '',
                execution_id TEXT,
                retry_of TEXT,
                decided_by TEXT NOT NULL DEFAULT '',
                decision_note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                decided_at TEXT,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_api_approvals_status_created ON api_approvals(status, created_at DESC)",
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_api_approvals_idempotency
            ON api_approvals(action_type, idempotency_key)
            WHERE idempotency_key IS NOT NULL
            """,
            """
            CREATE TABLE IF NOT EXISTS api_schedules (
                schedule_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                workflow_id TEXT NOT NULL,
                params_json TEXT NOT NULL DEFAULT '{}',
                schedule_type TEXT NOT NULL,
                interval_seconds INTEGER,
                cron_expression TEXT,
                enabled INTEGER NOT NULL DEFAULT 1,
                allow_overlap INTEGER NOT NULL DEFAULT 0,
                last_run_at TEXT,
                next_run_at TEXT,
                created_by TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_api_schedules_enabled_next ON api_schedules(enabled, next_run_at)",
            """
            CREATE TABLE IF NOT EXISTS api_audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                resource_id TEXT NOT NULL,
                outcome TEXT NOT NULL,
                request_id TEXT NOT NULL DEFAULT '',
                client_ip TEXT NOT NULL DEFAULT '',
                details_json TEXT NOT NULL DEFAULT '{}'
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_api_audit_ts ON api_audit_logs(ts DESC, id DESC)",
            "CREATE INDEX IF NOT EXISTS idx_api_audit_resource ON api_audit_logs(resource_type, resource_id)",
            """
            CREATE TABLE IF NOT EXISTS api_scheduler_locks (
                lock_name TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
        ],
    ),
    (
        2,
        "create_api_outreach_status",
        [
            """
            CREATE TABLE IF NOT EXISTS api_outreach_status (
                target_key TEXT PRIMARY KEY,
                company TEXT NOT NULL,
                recipient_email TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                sent_ref TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """,
        ],
    ),
]

LATEST_SCHEMA_VERSION = MIGRATIONS[-1][0] if MIGRATIONS else 0


def apply_migrations(db_path: str | Path) -> int:
    """Apply all pending `api_*` migrations transactionally and return the current version."""
    target = Path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(target), isolation_level=None, timeout=10.0)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")

        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS api_schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                )
                """
            )
            applied = {
                int(row["version"])
                for row in conn.execute("SELECT version FROM api_schema_migrations").fetchall()
            }
            for version, name, statements in MIGRATIONS:
                if version in applied:
                    continue
                for sql in statements:
                    conn.execute(sql)
                conn.execute(
                    "INSERT INTO api_schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (version, name, _utc_now_iso()),
                )
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS ver FROM api_schema_migrations"
            ).fetchone()
            conn.execute("COMMIT")
            return int(row["ver"]) if row is not None else 0
        except Exception:
            conn.execute("ROLLBACK")
            raise
