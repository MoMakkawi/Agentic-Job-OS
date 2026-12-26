"""Unified log & audit query service with mandatory secret redaction."""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path
from typing import Any, Optional

from api.persistence.store import APIStore
from api.security.redaction import redact_string, redact_value


class LogQueryService:
    """Aggregates execution logs, audit logs, and `data/logs/pipeline.jsonl` safely."""

    def __init__(self, store: APIStore, pipeline_log_path: Optional[str | Path] = None) -> None:
        self.store = store
        self.pipeline_log_path = Path(pipeline_log_path) if pipeline_log_path else None

    def _read_pipeline_jsonl(
        self,
        *,
        level: Optional[str] = None,
        layer: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        max_scan: int = 2000,
    ) -> list[dict[str, Any]]:
        if self.pipeline_log_path is None or not self.pipeline_log_path.is_file():
            return []
        try:
            with self.pipeline_log_path.open("r", encoding="utf-8", errors="replace") as fh:
                lines = deque(fh, maxlen=max_scan)
        except OSError:
            return []

        want_level = level.strip().upper() if level else None
        want_layer = layer.strip().lower() if layer else None
        out: list[dict[str, Any]] = []
        for idx, raw_line in enumerate(lines):
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                rec = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            ts = str(rec.get("ts") or "")
            rec_level = str(rec.get("level") or "INFO").upper()
            rec_layer = str(rec.get("layer") or "pipeline")
            if want_level and rec_level != want_level:
                continue
            if want_layer and rec_layer.lower() != want_layer:
                continue
            if since and ts < since:
                continue
            if until and ts > until:
                continue
            out.append(
                {
                    "id": f"pipe_{idx}_{ts}",
                    "source": "pipeline",
                    "execution_id": None,
                    "ts": ts,
                    "level": rec_level,
                    "layer": rec_layer,
                    "message": redact_string(str(rec.get("message") or "")),
                    "data": redact_value(rec.get("data") if isinstance(rec.get("data"), dict) else {}),
                }
            )
        return out

    def list_logs(
        self,
        *,
        source: Optional[str] = None,
        severity: Optional[str] = None,
        execution_id: Optional[str] = None,
        layer: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        src = (source or "all").strip().lower()
        lim = max(1, int(limit))
        off = max(0, int(offset))

        if execution_id:
            if src not in ("all", "execution"):
                return [], 0
            return self.store.list_execution_logs(
                execution_id=execution_id,
                level=severity,
                layer=layer,
                since=since,
                until=until,
                limit=lim,
                offset=off,
                ascending=False,
            )

        if src == "execution":
            return self.store.list_execution_logs(
                level=severity,
                layer=layer,
                since=since,
                until=until,
                limit=lim,
                offset=off,
                ascending=False,
            )
        if src == "audit":
            if layer and layer.strip().lower() != "audit":
                return [], 0
            return self.store.list_audit_logs(
                since=since,
                until=until,
                level=severity,
                limit=lim,
                offset=off,
            )
        if src == "pipeline":
            items = self._read_pipeline_jsonl(
                level=severity, layer=layer, since=since, until=until
            )
            items.sort(key=lambda e: e.get("ts") or "", reverse=True)
            return items[off : off + lim], len(items)

        # Combined feed across execution + audit + pipeline JSONL
        fetch_window = min(500, off + lim)
        exec_items, _ = self.store.list_execution_logs(
            level=severity,
            layer=layer,
            since=since,
            until=until,
            limit=fetch_window,
            offset=0,
            ascending=False,
        )
        audit_items: list[dict[str, Any]] = []
        if not layer or layer.strip().lower() == "audit":
            audit_items, _ = self.store.list_audit_logs(
                since=since,
                until=until,
                level=severity,
                limit=fetch_window,
                offset=0,
            )
        pipe_items = self._read_pipeline_jsonl(
            level=severity, layer=layer, since=since, until=until
        )

        combined = [*exec_items, *audit_items, *pipe_items]
        combined.sort(key=lambda e: e.get("ts") or "", reverse=True)
        total = len(combined)
        return combined[off : off + lim], total
