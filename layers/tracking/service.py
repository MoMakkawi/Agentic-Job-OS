"""Layer 4 service — Tracking, pipeline funnel status, and Excel/CSV exports."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from shared.control import check_stop
from shared.db import JobStorage
from shared.logging import get_logger, log_event
from shared.models import SearchConfig

logger = get_logger("tracking")


def print_status(storage: JobStorage) -> None:
    counts = storage.get_status_counts()
    l2 = storage.get_layer2_stats()
    cache_counts = storage.get_url_cache_counts()
    artifact_counts = storage.get_agent_artifact_counts()
    print("\n=== PIPELINE STATUS ===")
    if counts:
        ordered = (
            "NEW",
            "CLEANED",
            "SCORED",
            "SHORTLISTED",
            "DRAFTED",
            "APPLIED",
            "FILTERED_OUT",
            "REJECTED",
            "DUPLICATE",
        )
        parts = [f"{s}={counts[s]}" for s in ordered if s in counts]
        print(f"DB totals:     {' | '.join(parts)}")
    else:
        print("DB totals:     (empty)")

    if l2.get("stages"):
        s_parts = [f"{k}={v}" for k, v in sorted(l2["stages"].items())]
        print(f"Evaluations:   {' | '.join(s_parts)}")
    if l2.get("tiers"):
        t_parts = [f"{t}={l2['tiers'][t]}" for t in ("A", "B", "C", "D") if t in l2["tiers"]]
        if t_parts:
            print(f"Tiers:         {' | '.join(t_parts)}")
    if l2.get("filter_categories"):
        f_parts = [f"{k}={v}" for k, v in l2["filter_categories"].items()]
        print(f"Filtered by:   {' | '.join(f_parts)}")
    if artifact_counts:
        a_parts = [f"{k}={artifact_counts[k]}" for k in sorted(artifact_counts)]
        print(f"Artifacts:     {' | '.join(a_parts)}")

    if cache_counts:
        c_parts = [f"{k}={cache_counts[k]}" for k in sorted(cache_counts)]
        print(f"URL cache:     {' | '.join(c_parts)}")
    else:
        print("URL cache:     (empty)")

    sess = storage.get_latest_session()
    if sess is None:
        print("Last session:  (none)")
        print("=======================\n")
        return

    print(
        f"Last session:  {sess['session_id']}  status={sess['status']}\n"
        f"  Started:     {sess['started_at']}\n"
        f"  Updated:     {sess['updated_at']}\n"
        f"  Sources:     {', '.join(sess['sources']) or 'none'}"
    )
    if sess["pause_reason"]:
        print(f"  Reason:      {sess['pause_reason']}")

    progress = storage.get_session_progress(sess["session_id"])
    for src in sess["sources"]:
        p = progress.get(src) or {"source_done": False, "units_done": 0, "candidates": {}}
        state = "DONE" if p["source_done"] else "PENDING"
        c = p["candidates"]
        c_str = (
            f"pending={c.get('PENDING', 0)}, done={c.get('DONE', 0)}, skipped={c.get('SKIPPED', 0)}"
            if c
            else "no queued details"
        )
        print(f"  - {src:<20} {state:<7} | units_done={p['units_done']} | {c_str}")
    if sess["status"] in ("PAUSED", "RUNNING"):
        print("Tip: run 'python main.py scrape --resume' to continue where this session stopped.")
    print("=======================\n")


def run_standalone_excel_export(db_path: Path, excel_path: Path) -> int:
    check_stop("track.export")
    if not db_path.exists():
        logger.warning("No database found yet at %s", db_path)
        return 1
    storage = JobStorage(db_path)
    saved_xlsx, _ = storage.export_tracker(excel_path=excel_path, csv_path=None)
    total = sum(storage.get_status_counts().values())
    log_event(logger, 20, f"Exported {total} job(s) to {saved_xlsx}", count=total, path=str(saved_xlsx))
    return 0


class TrackingService:
    """Reusable facade called by both the CLI and the future Dashboard."""

    def __init__(self, config: SearchConfig, storage: JobStorage) -> None:
        self.config = config
        self.storage = storage

    def status_snapshot(self) -> dict:
        return {
            "status_counts": self.storage.get_status_counts(),
            "layer2": self.storage.get_layer2_stats(),
            "url_cache": self.storage.get_url_cache_counts(),
            "agent_artifacts": self.storage.get_agent_artifact_counts(),
            "last_session": self.storage.get_latest_session(),
        }

    def print_status(self) -> None:
        print_status(self.storage)

    def export_excel(self, path: Optional[str | Path] = None) -> Path:
        target = Path(path) if path else Path(self.config.storage.excel_path)
        saved_xlsx, _ = self.storage.export_tracker(excel_path=target, csv_path=None)
        return saved_xlsx

    def export_tracker(self) -> tuple[Path, Optional[Path]]:
        return self.storage.export_tracker(
            excel_path=self.config.storage.excel_path,
            csv_path=self.config.storage.csv_path,
        )
