"""Thread-safe live execution progress tracker for workflows and agents."""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Optional

from api.security.redaction import redact_string

WORKFLOW_LABELS: dict[str, str] = {
    "refresh_pipeline": "Full Refresh Pipeline",
    "scrape": "Job Discovery (Scrape)",
    "clean": "Cleaning Gate",
    "score": "CV Scoring",
    "export_excel": "Excel Export",
    "motivation_letter": "Motivation Letter Agent",
    "outreach_swarm": "Outreach Swarm",
    "swarm_outreach": "Outreach Swarm",
}

DEFAULT_STEPS: dict[str, list[tuple[str, str]]] = {
    "refresh_pipeline": [("scrape", "Scrape"), ("clean", "Clean"), ("score", "Score")],
    "scrape": [("scrape", "Scrape")],
    "clean": [("clean", "Clean")],
    "score": [("score", "Score")],
    "export_excel": [("export", "Export Excel")],
    "motivation_letter": [("letter", "Draft & Render Letter")],
    "outreach_swarm": [("outreach", "Outreach Swarm")],
    "swarm_outreach": [("outreach", "Outreach Swarm")],
}

SOURCE_DISPLAY_LABELS: dict[str, str] = {
    "hellowork": "HelloWork",
    "glassdoor": "Glassdoor",
    "jobteaser": "JobTeaser",
    "welcometothejungle": "WTTJ",
    "ats_boards": "ATS Boards",
    "startupmap": "StartupMap",
    "stationf": "Station F",
    "companies": "Direct Sites",
}

_SOURCE_PREFIX_MAP: dict[str, str] = {
    "hellowork": "hellowork",
    "hw": "hellowork",
    "glassdoor": "glassdoor",
    "gd": "glassdoor",
    "jobteaser": "jobteaser",
    "jt": "jobteaser",
    "wttj": "welcometothejungle",
    "welcometothejungle": "welcometothejungle",
    "ats": "ats_boards",
    "ats_boards": "ats_boards",
    "startupmap": "startupmap",
    "stationf": "stationf",
    "companies": "companies",
}

_SOURCE_ORDER = tuple(SOURCE_DISPLAY_LABELS.keys())

_DIVIDER_RE = re.compile(r"^[\s=\-_─]+$")
_PARALLEL_SOURCES_RE = re.compile(r"\[parallel\]\s+Running\s+\d+\s+source\(s\).*?\(([^)]+)\)", re.IGNORECASE)
_SOURCE_TAG_RE = re.compile(r"^\[([a-zA-Z0-9_:\-]+)\]\s*(.*)$")
_FETCH_DETAIL_RE = re.compile(r"Fetching detail\s+(\d+/\d+)", re.IGNORECASE)
_SITEMAP_SHARD_RE = re.compile(r"Reading sitemap shard\s+(\d+/\d+)", re.IGNORECASE)
_MATCHED_OFFERS_RE = re.compile(r"Matched\s+(\d+)\b", re.IGNORECASE)
_PAGE_RE = re.compile(r"page\s+(\d+/\d+)", re.IGNORECASE)
_TOTAL_COLLECTED_RE = re.compile(r"Total collected:\s*(\d+)", re.IGNORECASE)
_CHECKPOINT_RE = re.compile(
    r"\[checkpoint\]\s+Committed\s+(\d+)\s+streamed offer\(s\)\s*\(new=(\d+),\s*dups=(\d+)\)",
    re.IGNORECASE,
)
_CLEANING_COMPLETE_RE = re.compile(
    r"Cleaning complete:\s*evaluated=(\d+),\s*kept=(\d+),\s*filtered_out=(\d+)",
    re.IGNORECASE,
)
_SCORING_COMPLETE_RE = re.compile(
    r"Scoring complete:\s*scored=(\d+)(?:,\s*shortlisted=(\d+))?",
    re.IGNORECASE,
)
_PAUSED_RE = re.compile(r"SCRAPING PAUSED\s*\(([^)]+)\)", re.IGNORECASE)
_WARNING_MARKERS = ("human intervention required", "warning:", "rate limit", "anti-bot", "offline", "failed to fetch")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _format_scrape_counter_detail(counters: dict[str, int]) -> str:
    parts: list[str] = []
    if counters.get("new", 0) > 0:
        parts.append(f"+{counters['new']} new")
    if counters.get("duplicates", 0) > 0:
        parts.append(f"{counters['duplicates']} dup")
    if not parts and counters.get("fetched", 0) > 0:
        parts.append(f"{counters['fetched']} fetched")
    return " · ".join(parts)


class ExecutionProgressTracker:
    """Tracks live stage progress, per-source status, counters, and recent lines for an execution."""

    def __init__(self, execution_id: str, kind: str, target_id: str) -> None:
        self.execution_id = execution_id
        self.kind = kind
        self.target_id = target_id
        self.workflow_label = WORKFLOW_LABELS.get(target_id, target_id.replace("_", " ").title())
        self.started_monotonic = time.monotonic()
        self._lock = threading.Lock()
        self._steps: list[dict[str, str]] = [
            {"id": sid, "label": slabel, "status": "pending", "detail": ""}
            for sid, slabel in DEFAULT_STEPS.get(target_id, [(target_id, self.workflow_label)])
        ]
        self._stage: str = self._steps[0]["id"] if self._steps else target_id
        self._current_activity: str = f"Starting {self.workflow_label}..."
        self._sources: dict[str, dict[str, str]] = {}
        self._counters: dict[str, int] = {
            "fetched": 0,
            "new": 0,
            "duplicates": 0,
            "cleaned": 0,
            "filtered_out": 0,
            "scored": 0,
            "shortlisted": 0,
        }
        self._recent_lines: deque[dict[str, str]] = deque(maxlen=25)
        self._last_detail_persist: dict[str, float] = {}

    def init_steps(self, steps: list[tuple[str, str]], *, force: bool = False) -> None:
        with self._lock:
            if not force and len(self._steps) > 1:
                return
            self._steps = [
                {"id": sid, "label": slabel, "status": "pending", "detail": ""}
                for sid, slabel in steps
            ]
            if self._steps:
                self._stage = self._steps[0]["id"]

    def _find_step(self, step_id: str) -> Optional[dict[str, str]]:
        for step in self._steps:
            if step["id"] == step_id:
                return step
        return None

    def start_step(self, step_id: str, detail: str = "") -> None:
        with self._lock:
            for step in self._steps:
                if step["id"] != step_id and step["status"] == "running":
                    step["status"] = "completed"
            target = self._find_step(step_id)
            if target is not None:
                target["status"] = "running"
                if detail:
                    target["detail"] = detail
            self._stage = step_id
            if detail:
                self._current_activity = detail

    def complete_step(
        self,
        step_id: str,
        detail: str = "",
        counters: Optional[dict[str, int]] = None,
    ) -> None:
        with self._lock:
            if counters:
                for k, v in counters.items():
                    if k in self._counters and v is not None:
                        self._counters[k] = int(v)
            target = self._find_step(step_id)
            if target is not None:
                target["status"] = "completed"
                if detail:
                    target["detail"] = detail
                elif step_id == "scrape":
                    auto = _format_scrape_counter_detail(self._counters)
                    if auto:
                        target["detail"] = auto
            if detail:
                self._current_activity = detail
            if step_id == "scrape":
                for src in self._sources.values():
                    if src["status"] == "running":
                        src["status"] = "done"

    def finalize(self, final_status: str, message: str = "") -> None:
        norm_status = final_status.lower()
        step_terminal = (
            "completed"
            if norm_status == "completed"
            else ("cancelled" if norm_status == "cancelled" else "failed")
        )
        with self._lock:
            for step in self._steps:
                if step["status"] == "running":
                    step["status"] = step_terminal
            if norm_status == "completed":
                for src in self._sources.values():
                    if src["status"] == "running":
                        src["status"] = "done"
            elif norm_status in ("failed", "cancelled"):
                for src in self._sources.values():
                    if src["status"] == "running":
                        src["status"] = "warning"
            if message:
                self._current_activity = redact_string(message)[:300]

    def _ensure_source(self, canonical_key: str) -> dict[str, str]:
        entry = self._sources.get(canonical_key)
        if entry is None:
            entry = {
                "key": canonical_key,
                "label": SOURCE_DISPLAY_LABELS.get(canonical_key, canonical_key.replace("_", " ").title()),
                "status": "running",
                "detail": "starting...",
            }
            self._sources[canonical_key] = entry
        return entry

    def ingest_line(
        self,
        raw_line: str,
        *,
        layer: str = "pipeline",
        level: str = "INFO",
    ) -> tuple[bool, str, str]:
        """Parse one log/stdout line to update live progress.

        Returns `(should_persist_to_db, inferred_layer, inferred_level)`.
        """
        cleaned = redact_string((raw_line or "").strip())
        if not cleaned or _DIVIDER_RE.match(cleaned):
            return False, layer, level

        inferred_layer = layer
        inferred_level = (level or "INFO").upper()
        if inferred_level == "WARN":
            inferred_level = "WARNING"

        low = cleaned.lower()
        is_detail_progress = False
        source_key_for_throttle: Optional[str] = None
        is_warning_line = any(m in low for m in _WARNING_MARKERS) or cleaned.startswith("[!]")
        if is_warning_line and inferred_level == "INFO":
            inferred_level = "WARNING"

        with self._lock:
            self._current_activity = cleaned[:300]

            # [parallel] Running N source(s) concurrently (hellowork,jobteaser,...)
            pm = _PARALLEL_SOURCES_RE.search(cleaned)
            if pm:
                for raw_src in pm.group(1).split(","):
                    key = _SOURCE_PREFIX_MAP.get(raw_src.strip().lower(), raw_src.strip().lower())
                    if key:
                        self._ensure_source(key)
                inferred_layer = "scraping"

            # [!] SCRAPING PAUSED (jobteaser) — ...
            pause_m = _PAUSED_RE.search(cleaned)
            if pause_m:
                raw_src = pause_m.group(1).strip().lower()
                key = _SOURCE_PREFIX_MAP.get(raw_src, raw_src)
                src = self._ensure_source(key)
                src["status"] = "warning"
                src["detail"] = "paused"
                inferred_layer = f"scraping.{key}"
                inferred_level = "WARNING"

            # [checkpoint] Committed N streamed offer(s) (new=X, dups=Y)
            cp_m = _CHECKPOINT_RE.search(cleaned)
            if cp_m:
                self._counters["fetched"] = max(self._counters["fetched"], int(cp_m.group(1)))
                self._counters["new"] = int(cp_m.group(2))
                self._counters["duplicates"] = int(cp_m.group(3))
                scrape_step = self._find_step("scrape")
                if scrape_step is not None:
                    detail = _format_scrape_counter_detail(self._counters)
                    if detail:
                        scrape_step["detail"] = detail
                inferred_layer = "scraping"

            elif cleaned.startswith("[enrich]"):
                self._counters["fetched"] += 1
                inferred_layer = "scraping"

            # Source-tagged lines: [hellowork] ..., [jobteaser] ..., [wttj] ...
            tag_m = _SOURCE_TAG_RE.match(cleaned)
            if tag_m:
                raw_tag = tag_m.group(1).strip().lower()
                rest = tag_m.group(2).strip()
                if raw_tag in _SOURCE_PREFIX_MAP:
                    canon_src = _SOURCE_PREFIX_MAP[raw_tag]
                    src = self._ensure_source(canon_src)
                    inferred_layer = f"scraping.{canon_src}"

                    if is_warning_line:
                        src["status"] = "warning"
                    elif src["status"] == "pending":
                        src["status"] = "running"

                    det_m = _FETCH_DETAIL_RE.search(rest)
                    sm_m = _SITEMAP_SHARD_RE.search(rest)
                    match_m = _MATCHED_OFFERS_RE.search(rest)
                    pg_m = _PAGE_RE.search(rest)
                    tot_m = _TOTAL_COLLECTED_RE.search(rest)

                    if tot_m:
                        src["status"] = "done"
                        src["detail"] = f"{tot_m.group(1)} collected"
                    elif det_m:
                        src["detail"] = det_m.group(1)
                        is_detail_progress = True
                        source_key_for_throttle = canon_src
                    elif sm_m:
                        src["detail"] = f"sitemap {sm_m.group(1)}"
                        is_detail_progress = True
                        source_key_for_throttle = canon_src
                    elif match_m:
                        src["detail"] = f"{match_m.group(1)} matched"
                    elif pg_m:
                        src["detail"] = f"p{pg_m.group(1)}"
                        is_detail_progress = True
                        source_key_for_throttle = canon_src
                    elif "skipped" in rest.lower() or "skipping" in rest.lower():
                        is_detail_progress = True
                        source_key_for_throttle = canon_src
                    elif "fetching sitemap index" in rest.lower():
                        src["detail"] = "reading sitemap"
                    elif "stopping detail fetch" in rest.lower():
                        src["status"] = "warning"
                        src["detail"] = "stopped early"
                    elif "human intervention" in rest.lower():
                        src["status"] = "warning"
                        src["detail"] = "blocked/paused"

            # Cleaning & Scoring summary lines
            cl_m = _CLEANING_COMPLETE_RE.search(cleaned)
            if cl_m:
                self._counters["cleaned"] = int(cl_m.group(2))
                self._counters["filtered_out"] = int(cl_m.group(3))
                clean_step = self._find_step("clean")
                if clean_step is not None:
                    clean_step["detail"] = f"{cl_m.group(2)} cleaned · {cl_m.group(3)} filtered"

            sc_m = _SCORING_COMPLETE_RE.search(cleaned)
            if sc_m:
                self._counters["scored"] = int(sc_m.group(1))
                if sc_m.group(2) is not None:
                    self._counters["shortlisted"] = int(sc_m.group(2))
                    sc_step = self._find_step("score")
                    if sc_step is not None:
                        sc_step["detail"] = f"{sc_m.group(1)} scored · {sc_m.group(2)} shortlisted"

            self._recent_lines.append(
                {
                    "ts": _utc_now_iso(),
                    "level": inferred_level,
                    "layer": inferred_layer,
                    "message": cleaned,
                }
            )

            # Decide whether to persist this line to api_execution_logs (throttle repetitive detail lines).
            should_persist = True
            if is_detail_progress and not is_warning_line and source_key_for_throttle:
                now = time.monotonic()
                last = self._last_detail_persist.get(source_key_for_throttle, 0.0)
                if now - last < 2.0:
                    should_persist = False
                else:
                    self._last_detail_persist[source_key_for_throttle] = now

        return should_persist, inferred_layer, inferred_level

    def counters_copy(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counters)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            steps = [dict(s) for s in self._steps]
            total_stages = len(steps) or 1
            stage_index = 1
            stage_label = self.workflow_label
            for idx, step in enumerate(steps, start=1):
                if step["id"] == self._stage:
                    stage_index = idx
                    stage_label = step["label"]
                    break
            ordered_sources: list[dict[str, str]] = []
            seen: set[str] = set()
            for key in _SOURCE_ORDER:
                if key in self._sources:
                    ordered_sources.append(dict(self._sources[key]))
                    seen.add(key)
            for key, val in self._sources.items():
                if key not in seen:
                    ordered_sources.append(dict(val))

            return {
                "workflow_label": self.workflow_label,
                "stage": self._stage,
                "stage_index": stage_index,
                "total_stages": total_stages,
                "stage_label": stage_label,
                "steps": steps,
                "current_activity": self._current_activity,
                "sources": ordered_sources,
                "counters": dict(self._counters),
                "elapsed_sec": round(max(0.0, time.monotonic() - self.started_monotonic), 1),
                "recent_lines": list(self._recent_lines),
            }


_active_tracker_lock = threading.Lock()
_active_tracker: Optional[ExecutionProgressTracker] = None


def set_active_tracker(tracker: Optional[ExecutionProgressTracker]) -> None:
    global _active_tracker
    with _active_tracker_lock:
        _active_tracker = tracker


def get_active_tracker() -> Optional[ExecutionProgressTracker]:
    with _active_tracker_lock:
        return _active_tracker


def report_stage_start(step_id: str, detail: str = "") -> None:
    tracker = get_active_tracker()
    if tracker is not None:
        tracker.start_step(step_id, detail)


def report_stage_complete(
    step_id: str,
    detail: str = "",
    counters: Optional[dict[str, int]] = None,
) -> None:
    tracker = get_active_tracker()
    if tracker is not None:
        tracker.complete_step(step_id, detail, counters=counters)


def build_fallback_progress(record: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Build a summary progress payload for queued or persisted terminal executions."""
    target_id = str(record.get("target_id") or "")
    status = str(record.get("status") or "")
    workflow_label = WORKFLOW_LABELS.get(target_id, target_id.replace("_", " ").title())
    step_defs = DEFAULT_STEPS.get(target_id, [(target_id, workflow_label)])

    elapsed = 0.0
    started_at = record.get("started_at")
    finished_at = record.get("finished_at")
    if started_at and finished_at:
        try:
            t0 = datetime.fromisoformat(str(started_at).replace("Z", "+00:00"))
            t1 = datetime.fromisoformat(str(finished_at).replace("Z", "+00:00"))
            elapsed = round(max(0.0, (t1 - t0).total_seconds()), 1)
        except ValueError:
            elapsed = 0.0

    if status == "queued":
        steps = [
            {"id": sid, "label": slabel, "status": "pending", "detail": ""}
            for sid, slabel in step_defs
        ]
        return {
            "workflow_label": workflow_label,
            "stage": "queued",
            "stage_index": 0,
            "total_stages": len(steps),
            "stage_label": "Queued",
            "steps": steps,
            "current_activity": "Queued — waiting for worker pickup...",
            "sources": [],
            "counters": {},
            "elapsed_sec": 0.0,
            "recent_lines": [],
        }

    result = record.get("result") if isinstance(record.get("result"), dict) else {}
    counters: dict[str, int] = {}
    steps = []
    step_status = (
        "completed"
        if status == "completed"
        else ("cancelled" if status == "cancelled" else ("failed" if status == "failed" else "running"))
    )
    for sid, slabel in step_defs:
        detail = ""
        if sid == "clean":
            clean_res = result.get("clean") if isinstance(result.get("clean"), dict) else result
            if "kept" in clean_res:
                kept = int(clean_res.get("kept") or 0)
                filt = int(clean_res.get("filtered_out") or 0)
                counters["cleaned"] = kept
                counters["filtered_out"] = filt
                detail = f"{kept} cleaned · {filt} filtered"
        elif sid == "score":
            score_res = result.get("score") if isinstance(result.get("score"), dict) else result
            if "scored" in score_res:
                scored = int(score_res.get("scored") or 0)
                short = int(score_res.get("shortlisted") or 0)
                counters["scored"] = scored
                counters["shortlisted"] = short
                detail = f"{scored} scored · {short} shortlisted"
        elif sid == "scrape" and status == "completed":
            detail = "Completed"
        elif sid == "letter" and "generated" in result:
            detail = f"{int(result.get('generated') or 0)} generated"
        steps.append({"id": sid, "label": slabel, "status": step_status, "detail": detail})

    activity = (
        str(record.get("error_message") or "")
        or (f"{workflow_label} finished ({status})." if status in ("completed", "failed", "cancelled") else f"Running {workflow_label}...")
    )
    return {
        "workflow_label": workflow_label,
        "stage": steps[-1]["id"] if steps else target_id,
        "stage_index": len(steps),
        "total_stages": len(steps),
        "stage_label": steps[-1]["label"] if steps else workflow_label,
        "steps": steps,
        "current_activity": redact_string(activity)[:300],
        "sources": [],
        "counters": counters,
        "elapsed_sec": elapsed,
        "recent_lines": [],
    }
