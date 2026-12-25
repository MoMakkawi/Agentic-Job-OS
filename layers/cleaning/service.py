"""Layer 2a service — Cleaning (hard-filter gate, versioned caching, soft restore)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import threading
from typing import Any, Optional

from layers.cleaning.filters import filters_from_config
from layers.cleaning.gate import compute_gate_version, evaluate_offer_gate
from layers.scoring.config import ScoringConfig, load_scoring_config
from layers.scoring.profile import CandidateProfile, load_profile
from shared.control import is_stop_requested
from shared.db import JobStorage
from shared.logging import get_logger, log_event
from shared.models import JobOffer, JobStatus, SearchConfig

logger = get_logger("cleaning")


@dataclass
class CleanReport:
    evaluated: int = 0
    skipped_cached: int = 0
    kept: int = 0
    filtered_out: int = 0
    by_category: dict[str, int] = field(default_factory=dict)
    samples: dict[str, list[tuple[JobOffer, str]]] = field(default_factory=dict)
    gate_version: str = ""
    stopped: bool = False


def run_clean(
    config: SearchConfig,
    storage: JobStorage,
    scoring_cfg: ScoringConfig,
    profile: CandidateProfile,
    *,
    dry_run: bool = False,
    force: bool = False,
    stop_event: Optional[threading.Event] = None,
) -> CleanReport:
    """Apply the cleaning hard-filter gate to stored offers (never deletes rows)."""
    filters = filters_from_config(config)
    gate_version = compute_gate_version(
        config.filters_path,
        scoring_cfg.source_path or config.scoring_path,
        profile,
        scoring_cfg.gate,
    )
    report = CleanReport(gate_version=gate_version)
    log_event(
        logger,
        20,
        f"Starting cleaning ({'dry-run' if dry_run else 'apply'}) | gate_version={gate_version}",
        dry_run=dry_run,
        force=force,
        gate_version=gate_version,
    )

    existing_versions = storage.get_cleaning_versions()
    candidates: list[JobOffer] = []
    for st in (JobStatus.NEW.value, JobStatus.CLEANED.value, JobStatus.FILTERED_OUT.value):
        candidates.extend(storage.get_jobs_by_status(st))

    cat_counts: Counter[str] = Counter()
    samples: dict[str, list[tuple[JobOffer, str]]] = {}
    updates: list[tuple[JobOffer, Any]] = []

    for job in candidates:
        if is_stop_requested(stop_event):
            report.stopped = True
            logger.info("[stop] Stopping cleaning early — evaluated %d/%d offer(s).", report.evaluated + report.skipped_cached, len(candidates))
            break
        if (
            not force
            and job.status in (JobStatus.CLEANED.value, JobStatus.FILTERED_OUT.value)
            and existing_versions.get(job.url) == gate_version
        ):
            report.skipped_cached += 1
            continue

        decision = evaluate_offer_gate(job, filters, profile, scoring_cfg.gate)
        report.evaluated += 1
        if decision.keep:
            report.kept += 1
        else:
            report.filtered_out += 1
            cat = decision.category or "filter_rule"
            cat_counts[cat] += 1
            bucket = samples.setdefault(cat, [])
            if len(bucket) < 5:
                bucket.append((job, decision.reason))
        updates.append((job, decision))

    report.by_category = dict(cat_counts.most_common())
    report.samples = samples

    if not dry_run and updates:
        chunk_size = 500
        with storage.session():
            for start in range(0, len(updates), chunk_size):
                if start > 0 and is_stop_requested(stop_event):
                    report.stopped = True
                    logger.info("[stop] Stopped saving cleaning results at %d/%d row(s).", start, len(updates))
                    break
                chunk = updates[start : start + chunk_size]
                with storage.batch_transaction():
                    for job, dec in chunk:
                        storage.save_cleaning_result(
                            url=job.url,
                            status=dec.status,
                            gate_version=gate_version,
                            category=dec.category,
                            reason=dec.reason,
                            work_mode=dec.work_mode,
                            language_summary=dec.language_summary,
                            min_years=dec.min_years,
                            max_years=dec.max_years,
                            normalized_location=(
                                dec.normalized_location
                                if dec.keep and dec.normalized_location and dec.normalized_location != job.location
                                else ""
                            ),
                        )

    print_clean_report(report, dry_run=dry_run, profile=profile, scoring_cfg=scoring_cfg)
    return report


def print_clean_report(
    report: CleanReport,
    *,
    dry_run: bool,
    profile: CandidateProfile,
    scoring_cfg: ScoringConfig,
) -> None:
    mode = "DRY-RUN (no DB changes)" if dry_run else "APPLIED"
    langs = ", ".join(f"{k.upper()}={v}" for k, v in profile.languages.items()) or "none"
    modes = ", ".join(profile.work_modes_accepted) or "any"
    log_event(
        logger,
        20,
        f"Cleaning complete: evaluated={report.evaluated}, kept={report.kept}, filtered_out={report.filtered_out}, skipped={report.skipped_cached}",
        dry_run=dry_run,
        evaluated=report.evaluated,
        kept=report.kept,
        filtered_out=report.filtered_out,
        skipped=report.skipped_cached,
        by_category=report.by_category,
    )
    print(f"\n=== CLEANING REPORT — {mode} ===")
    print(
        f"Rules:        exp_policy={scoring_cfg.gate.normalized_policy()} | "
        f"min_desc={scoring_cfg.gate.min_description_chars} | "
        f"lang_policy={scoring_cfg.gate.normalized_lang_policy()} (gap>={scoring_cfg.gate.known_language_hard_reject_gap}) | "
        f"languages=[{langs}] | work_modes=[{modes}]"
    )
    print(f"Gate version: {report.gate_version}")
    if report.stopped:
        print("Stopped:      YES (partial progress preserved where saved)")
    print(f"Evaluated:    {report.evaluated} (skipped unchanged: {report.skipped_cached})")
    print(f"  CLEANED:      {report.kept}")
    print(f"  FILTERED_OUT: {report.filtered_out}")
    if report.by_category:
        print("\nFilter-out breakdown:")
        for cat, cnt in report.by_category.items():
            print(f"  - {cat:<26} {cnt}")
            for sample_job, reason in report.samples.get(cat, [])[:5]:
                print(
                    f"      * [{sample_job.source}] {sample_job.company} — {sample_job.title[:60]} "
                    f"({sample_job.location}) :: {reason[:110]}"
                )
    print("=" * 42 + "\n")


class CleaningService:
    """Reusable facade called by both the CLI and the future Dashboard."""

    def __init__(self, config: SearchConfig, storage: JobStorage) -> None:
        self.config = config
        self.storage = storage

    def run(
        self,
        *,
        dry_run: bool = False,
        force: bool = False,
        stop_event: Optional[threading.Event] = None,
    ) -> CleanReport:
        scoring_cfg = load_scoring_config(self.config.scoring_path)
        profile = load_profile(
            self.config.profile_path,
            cv_path=self.config.cv_path,
            cv_paths=self.config.cv_paths or None,
        )
        return run_clean(
            self.config,
            self.storage,
            scoring_cfg,
            profile,
            dry_run=dry_run,
            force=force,
            stop_event=stop_event,
        )

    def restore(self, category_or_reason: Optional[str] = None) -> int:
        return self.storage.restore_filtered_jobs(category_or_reason)
