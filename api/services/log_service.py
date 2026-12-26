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
        include_api_access: bool = False,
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
        show_access = include_api_access or want_layer == "api.access"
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
            msg = str(rec.get("message") or "")
            # Hide routine historical GET 200 polling noise unless explicitly filtering api.access
            if (
                not show_access
                and rec_layer.lower() == "api.access"
                and rec_level == "INFO"
                and msg.startswith("GET ")
                and " -> 200 " in msg
            ):
                continue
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
                    "message": redact_string(msg),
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
        q: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        sort_order: str = "desc",
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        src = (source or "all").strip().lower()
        lim = max(1, int(limit))
        off = max(0, int(offset))
        ascending = sort_order.strip().lower() == "asc"

        sev_tokens = [s.strip().upper() for s in (severity or "").split(",") if s.strip()]
        layer_tokens = [l.strip().lower() for l in (layer or "").split(",") if l.strip()]
        layer_set = set(layer_tokens)

        single_sev = sev_tokens[0] if len(sev_tokens) == 1 else None
        is_single_success = single_sev == "SUCCESS"
        db_severity = (
            ("WARNING" if single_sev == "WARN" else single_sev)
            if (single_sev and not is_single_success)
            else None
        )
        need_sev_post = len(sev_tokens) > 1 or is_single_success

        db_layer = layer_tokens[0] if len(layer_tokens) == 1 else None
        need_layer_post = len(layer_tokens) > 1
        include_api_access = "api.access" in layer_set

        q_low = q.strip().lower() if q else None

        def _matches_severity(it: dict[str, Any]) -> bool:
            if not sev_tokens:
                return True
            it_lvl = str(it.get("level") or "").upper()
            it_msg = str(it.get("message") or "").lower()
            for tok in sev_tokens:
                if tok == "SUCCESS":
                    if it_lvl == "SUCCESS" or any(
                        m in it_msg
                        for m in ("shortlist", "completed", "rendered", "verified", "saved", " ok", "success")
                    ):
                        return True
                elif tok in ("WARN", "WARNING"):
                    if it_lvl in ("WARN", "WARNING"):
                        return True
                elif it_lvl == tok:
                    return True
            return False

        def _post_filter(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
            out = items
            if need_sev_post:
                out = [it for it in out if _matches_severity(it)]
            if need_layer_post:
                out = [it for it in out if str(it.get("layer") or "").lower() in layer_set]
            if q_low:
                out = [
                    it
                    for it in out
                    if q_low in str(it.get("message") or "").lower()
                    or q_low in str(it.get("layer") or "").lower()
                    or q_low in str(it.get("id") or "").lower()
                    or q_low in json.dumps(it.get("data") or {}).lower()
                ]
            return out

        need_post = need_sev_post or need_layer_post or bool(q_low)
        query_limit = 500 if need_post else lim
        query_offset = 0 if need_post else off

        if execution_id:
            if src not in ("all", "execution"):
                return [], 0
            items, total = self.store.list_execution_logs(
                execution_id=execution_id,
                level=db_severity,
                layer=db_layer,
                since=since,
                until=until,
                limit=query_limit,
                offset=query_offset,
                ascending=ascending,
            )
            if need_post:
                items = _post_filter(items)
                items.sort(key=lambda e: e.get("ts") or "", reverse=not ascending)
                return items[off : off + lim], len(items)
            return items, total

        if src == "execution":
            items, total = self.store.list_execution_logs(
                level=db_severity,
                layer=db_layer,
                since=since,
                until=until,
                limit=query_limit,
                offset=query_offset,
                ascending=ascending,
            )
            if need_post:
                items = _post_filter(items)
                items.sort(key=lambda e: e.get("ts") or "", reverse=not ascending)
                return items[off : off + lim], len(items)
            return items, total
        if src == "audit":
            if layer_set and "audit" not in layer_set:
                return [], 0
            items, total = self.store.list_audit_logs(
                since=since,
                until=until,
                level=db_severity,
                limit=query_limit,
                offset=query_offset,
            )
            if need_post or ascending:
                items = _post_filter(items)
                items.sort(key=lambda e: e.get("ts") or "", reverse=not ascending)
                return items[off : off + lim], len(items)
            return items, total
        if src == "pipeline":
            items = self._read_pipeline_jsonl(
                level=db_severity,
                layer=db_layer,
                include_api_access=include_api_access,
                since=since,
                until=until,
            )
            items = _post_filter(items)
            items.sort(key=lambda e: e.get("ts") or "", reverse=not ascending)
            return items[off : off + lim], len(items)

        # Combined feed across execution + audit + pipeline JSONL
        fetch_window = min(500, off + lim) if not need_post else 500
        exec_items, _ = self.store.list_execution_logs(
            level=db_severity,
            layer=db_layer,
            since=since,
            until=until,
            limit=fetch_window,
            offset=0,
            ascending=ascending,
        )
        audit_items: list[dict[str, Any]] = []
        if not layer_set or "audit" in layer_set:
            audit_items, _ = self.store.list_audit_logs(
                since=since,
                until=until,
                level=db_severity,
                limit=fetch_window,
                offset=0,
            )
        pipe_items = self._read_pipeline_jsonl(
            level=db_severity,
            layer=db_layer,
            include_api_access=include_api_access,
            since=since,
            until=until,
        )

        combined = _post_filter([*exec_items, *audit_items, *pipe_items])
        combined.sort(key=lambda e: e.get("ts") or "", reverse=not ascending)
        total = len(combined)
        return combined[off : off + lim], total

    def get_stats(self) -> dict[str, Any]:
        from datetime import datetime, timedelta, timezone

        since_iso = (
            (datetime.now(timezone.utc) - timedelta(hours=24))
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )
        items_24h, total_24h = self.list_logs(since=since_iso, limit=500, offset=0)
        if total_24h == 0:
            items_24h, _ = self.list_logs(limit=500, offset=0)
            display_total = len(items_24h)
        else:
            display_total = total_24h

        errors_warnings = sum(
            1
            for it in items_24h
            if str(it.get("level") or "").upper() in ("WARN", "WARNING", "ERROR", "CRITICAL")
        )
        errors_only = sum(
            1
            for it in items_24h
            if str(it.get("level") or "").upper() in ("ERROR", "CRITICAL")
        )
        success_rate = (
            round(max(0.0, (1.0 - (errors_only / max(1, len(items_24h)))) * 100.0), 1)
            if items_24h
            else 100.0
        )

        sources = sorted({str(it.get("layer") or "pipeline") for it in items_24h if it.get("layer")})
        running_execs, _ = self.store.list_executions(
            kind="agent", target_id="outreach_swarm", status="running", limit=10, offset=0
        )
        running_wfs, _ = self.store.list_executions(
            kind="workflow", target_id="swarm_outreach", status="running", limit=10, offset=0
        )
        return {
            "total_24h": display_total,
            "errors_warnings": errors_warnings,
            "active_swarm_runs": len(running_execs) + len(running_wfs),
            "success_rate": success_rate,
            "sources": sources,
        }
