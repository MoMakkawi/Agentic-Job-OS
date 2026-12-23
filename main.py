"""CLI entry point for the local, human-in-the-loop job search pipeline (powered by Scrapling)."""

from __future__ import annotations

import argparse
import inspect
import os
import queue
import signal
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

from core.checkpoint import NetworkGuard, RunCheckpoint
from core.concurrency import (
    HostRateLimiterRegistry,
    compute_concurrency_plan,
    parse_concurrency_setting,
)
from core.dedup import (
    DedupIndex,
    canonicalize_url,
    compute_content_hash,
    deduplicate_batch,
    detect_language,
)
from core.extractor import extract_offer_metadata
from core.filters import filters_from_config, matches_stored_job
from core.matcher import (
    generate_motivation_letter,
    load_cv,
    resolve_llm_provider,
    score_job,
)
from core.models import JobOffer, JobStatus, RunStats, SearchConfig, load_config
from core.storage import JobStorage
from scrapers.ats_boards import ATSBoardsScraper
from scrapers.base import (
    HumanInterventionRequiredError,
    NetworkOfflineError,
    ScrapingCancelledError,
)
from scrapers.companies import CompanySitesScraper, list_company_classes
from scrapers.hellowork import HelloWorkScraper
from scrapers.jobteaser import JobTeaserScraper
from scrapers.startupmap import StartupMapScraper
from scrapers.stationf import StationFScraper
from scrapers.welcometothejungle import WelcomeToTheJungleScraper

BOARD_SOURCES = ("hellowork", "jobteaser", "welcometothejungle", "startupmap", "stationf")

SCRAPERS = {
    "hellowork": HelloWorkScraper,
    "ats_boards": ATSBoardsScraper,
    "jobteaser": JobTeaserScraper,
    "welcometothejungle": WelcomeToTheJungleScraper,
    "startupmap": StartupMapScraper,
    "stationf": StationFScraper,
    "companies": CompanySitesScraper,
}

# Ensure French accents and symbols print cleanly in Windows PowerShell/cmd.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Local human-in-the-loop job search pipeline powered by Scrapling (no auto-apply)."
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="Path to YAML configuration file (default: config.yaml).",
    )
    parser.add_argument(
        "--filters",
        default=None,
        help="Path to shared filters YAML file (overrides filters_path in config.yaml).",
    )
    parser.add_argument(
        "--companies",
        default=None,
        help="Path to operational companies YAML file (overrides companies_path in config.yaml).",
    )
    parser.add_argument(
        "--company",
        dest="company",
        action="append",
        default=None,
        help="Limit direct company scraping to specific slug(s) (repeatable or comma-separated; defaults --source to companies).",
    )
    parser.add_argument(
        "--list-companies",
        action="store_true",
        help="List all auto-discovered direct company scrapers and exit without modifying jobs.db.",
    )
    parser.add_argument(
        "--source",
        choices=[
            "all",
            "boards",
            "hellowork",
            "ats_boards",
            "jobteaser",
            "welcometothejungle",
            "startupmap",
            "stationf",
            "companies",
        ],
        default=None,
        help="Job source to scrape: 'boards' (Part 1), 'companies' (Part 2), a single source, or 'all'.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Scrape and run 3-layer deduplication without writing to jobs.db, exporting spreadsheets, or generating letters.",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="Maximum search pages / sitemap shards to scan per source (0 = ALL).",
    )
    parser.add_argument(
        "--max-jobs",
        type=int,
        default=None,
        help="Maximum job offers to return per source (0 = unlimited).",
    )
    parser.add_argument(
        "--keyword",
        default=None,
        help="Optional single keyword override for quick targeted runs.",
    )
    parser.add_argument(
        "--skip-scrape",
        action="store_true",
        help="Skip Stage 1 scraping and only run maintenance/scoring/letter generation on stored DB rows.",
    )
    parser.add_argument(
        "--catch-only",
        "--skip-score",
        dest="skip_score",
        action="store_true",
        help="Catch, deduplicate, enrich, and store jobs without running Stage 2 CV scoring.",
    )
    parser.add_argument(
        "--expire-stale-days",
        type=int,
        default=None,
        help="Soft-archive untouched NEW/SHORTLISTED rows not seen in >= N days (0 disables; overrides config.yaml).",
    )
    parser.add_argument(
        "--listing-only",
        action="store_true",
        help="Collect listing cards only (skip fetching detail pages).",
    )
    parser.add_argument(
        "--fetch-details",
        action="store_true",
        help="Fetch individual detail pages where supported (overrides listing_only: true in config.yaml).",
    )
    parser.add_argument(
        "--remove-duplicates",
        action="store_true",
        help="Delete all rows marked DUPLICATE from jobs.db and refresh Excel/CSV exports.",
    )
    parser.add_argument(
        "--reset-db",
        action="store_true",
        help="Back up existing jobs.db to output/backups/, reset the database and tracker files, and start fresh.",
    )
    parser.add_argument(
        "--prune-non-matching",
        action="store_true",
        help="Remove existing NEW rows in jobs.db that violate the shared filters in filters.yaml.",
    )
    parser.add_argument(
        "--backfill-extract",
        action="store_true",
        help="Extract easy_apply, years_required, required_languages, and language_levels for described DB rows missing them.",
    )
    parser.add_argument(
        "--generate-letters",
        action="store_true",
        help="Generate tailored motivation letters for all SHORTLISTED jobs in jobs.db.",
    )
    parser.add_argument(
        "--workers",
        "--concurrency",
        dest="workers",
        type=str,
        default=None,
        help="Per-source worker threads: 'auto' (adaptive) or a positive integer (overrides scraper.concurrency in config.yaml).",
    )
    parser.add_argument(
        "--sequential",
        action="store_true",
        help="Disable parallelism and run sources and requests strictly sequentially (1 worker).",
    )
    parser.add_argument(
        "--export-tracker",
        action="store_true",
        help="Export Excel (.xlsx) and CSV tracker files at the end of the run (overrides storage.export_tracker).",
    )
    parser.add_argument(
        "--export-excel",
        nargs="?",
        const="__DEFAULT__",
        default=None,
        metavar="PATH",
        help="Export jobs.db to an Excel (.xlsx) file (optional output path). Runs standalone when no scrape/maintenance flags are passed, or once at the end of a run.",
    )
    parser.add_argument(
        "--no-export",
        action="store_true",
        help="Skip Excel (.xlsx) and CSV tracker exports for this run.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume the latest unfinished (PAUSED/RUNNING) scraping session from SQLite checkpoint.",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Print DB totals, URL cache stats, and latest checkpoint session progress, then exit.",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="Abandon any previous paused session and start a new scrape session.",
    )
    parser.add_argument(
        "--ignore-cache",
        action="store_true",
        help="Ignore cached FILTERED/404 URLs in url_cache for this run.",
    )
    parser.add_argument(
        "--offline-wait",
        type=float,
        default=None,
        help="Seconds to wait for internet reconnection before pausing & saving checkpoint (0 = pause immediately).",
    )
    return parser.parse_args(argv)


def _print_summary(
    stats: RunStats,
    dry_run: bool,
    min_score: int = 70,
    status_counts: Optional[dict[str, int]] = None,
) -> None:
    mode = "DRY-RUN" if dry_run else "RUN"
    print(f"\n=== {mode} SUMMARY ===")
    print(f"Fetched:             {stats.fetched}")
    print(f"New:                 {stats.new}")
    print(f"Duplicates (total):  {stats.total_duplicates}")
    print(f"  - Layer 1 (URL):   {stats.duplicates_url}")
    print(f"  - Layer 2 (Key):   {stats.duplicates_composite}")
    print(f"  - Layer 3 (Fuzzy): {stats.duplicates_fuzzy}")
    if not dry_run:
        print(f"Shortlisted (>={min_score}):  {stats.shortlisted}")
        print(f"Rejected:            {stats.rejected}")
        print(f"Drafted letters:     {stats.drafted}")
        if status_counts:
            ordered = ("NEW", "SHORTLISTED", "DRAFTED", "APPLIED", "REJECTED", "EXPIRED", "DUPLICATE")
            parts = [f"{s}={status_counts[s]}" for s in ordered if s in status_counts]
            if parts:
                print(f"DB totals:           {' | '.join(parts)}")
    if stats.stopped_reason:
        print(f"Stopped early:       {stats.stopped_reason}")
    print("===================\n")


def _print_dry_run_preview(deduped: list) -> None:
    if not deduped:
        print("[dry-run] No job offers extracted.")
        return
    print(f"\n--- Extracted Offers Preview ({len(deduped)}) ---")
    for idx, (job, res) in enumerate(deduped, start=1):
        status_note = f"DUPLICATE ({res.layer}: {res.reason})" if res.is_duplicate else "NEW"
        desc_len = len(job.description or "")
        desc_preview = (job.description or "").replace("\n", " ")[:140]
        print(
            f"[{idx}] {status_note}\n"
            f"    source:             {job.source}\n"
            f"    job_id:             {job.job_id}\n"
            f"    title:              {job.title}\n"
            f"    company:            {job.company}\n"
            f"    location:           {job.location}\n"
            f"    contract_type:      {job.contract_type}\n"
            f"    posted_date:        {job.posted_date}\n"
            f"    language:           {job.language}\n"
            f"    easy_apply:         {job.easy_apply}\n"
            f"    years_required:     {job.years_required}\n"
            f"    required_languages: {job.required_languages}\n"
            f"    language_levels:    {job.language_levels}\n"
            f"    url:                {job.url}\n"
            f"    content_hash:       {job.content_hash[:16]}{'...' if job.content_hash else ''}\n"
            f"    description:        {desc_len} chars | {desc_preview}{'...' if desc_len > 140 else ''}"
        )


def _is_windows_tty() -> bool:
    return os.name == "nt" and sys.stdin is not None and sys.stdin.isatty()


def _poll_stop_keypress() -> bool:
    """Non-blocking check for 'q'/'Q' on interactive Windows terminals."""
    if not _is_windows_tty():
        return False
    try:
        import msvcrt

        while msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("q", "Q"):
                return True
    except Exception:
        return False
    return False


def _record_dedup_stat(stats: RunStats, layer: Optional[str]) -> None:
    if layer == "url":
        stats.duplicates_url += 1
    elif layer == "composite":
        stats.duplicates_composite += 1
    elif layer == "fuzzy":
        stats.duplicates_fuzzy += 1


def _persist_or_enrich_offer(
    job: JobOffer,
    *,
    storage: JobStorage,
    dedup_index: DedupIndex,
    existing_undescribed_by_url: dict[str, JobOffer],
    known_described_urls: set[str],
    fuzzy_threshold: float,
    stats: RunStats,
) -> None:
    """Persist a new offer or enrich an existing undescribed sitemap row in place."""
    job.url = canonicalize_url(job.url)
    if not job.content_hash and job.description:
        job.content_hash = compute_content_hash(job.description)
    if not job.language:
        job.language = detect_language(job.description)

    has_desc = len((job.description or "").strip()) >= 40
    existing_row = existing_undescribed_by_url.get(job.url)
    if existing_row is not None and has_desc:
        storage.update_job_enrichment(
            url=job.url,
            description=job.description,
            language=job.language,
            content_hash=job.content_hash,
            title=job.title,
            company=job.company,
            location=job.location,
            contract_type=job.contract_type,
            posted_date=job.posted_date,
            easy_apply=job.easy_apply,
            years_required=job.years_required,
            required_languages=job.required_languages,
            language_levels=job.language_levels,
            overwrite_metadata=True,
        )
        dedup_index.remove_url(job.url)
        res = dedup_index.check(job, fuzzy_threshold=fuzzy_threshold)
        if res.is_duplicate:
            if res.matched_url:
                storage.touch_seen(res.matched_url)
            if existing_row.status == JobStatus.NEW.value:
                job.status = JobStatus.DUPLICATE.value
                storage.mark_duplicate(
                    job.url,
                    res.reason or "",
                    duplicate_of=res.matched_url or "",
                )
            else:
                job.status = existing_row.status
            _record_dedup_stat(stats, res.layer)
        else:
            job.status = (
                JobStatus.NEW.value
                if existing_row.status == JobStatus.NEW.value
                else existing_row.status
            )
            dedup_index.add(job)
        existing_undescribed_by_url.pop(job.url, None)
        known_described_urls.add(job.url)
        stats.fetched += 1
        print(f"[enrich] Updated existing offer with full details: {job.company} — {job.title}")
        return

    res = dedup_index.check(job, fuzzy_threshold=fuzzy_threshold)
    if res.is_duplicate:
        job.status = JobStatus.DUPLICATE.value
        _record_dedup_stat(stats, res.layer)
        if res.layer == "url":
            storage.touch_seen(res.matched_url or job.url)
        else:
            if res.matched_url:
                storage.touch_seen(res.matched_url)
            storage.insert_job(
                job,
                dedup_reason=res.reason,
                duplicate_of=res.matched_url or "",
            )
    else:
        job.status = JobStatus.NEW.value
        dedup_index.add(job)
        stats.new += 1
        storage.insert_job(job)
    if has_desc:
        known_described_urls.add(job.url)
        existing_undescribed_by_url.pop(job.url, None)
    stats.fetched += 1


def _run_maintenance(args: argparse.Namespace, config: SearchConfig, storage: JobStorage) -> None:
    if args.remove_duplicates:
        removed_dups = storage.delete_duplicates()
        print(f"[dedup] Removed {removed_dups} DUPLICATE row(s) from jobs.db.")

    if args.prune_non_matching:
        filters = filters_from_config(config)
        pruned = storage.prune_non_matching_new(
            lambda job: matches_stored_job(job, filters).keep
        )
        print(f"[prune] Removed {pruned} old non-matching NEW row(s) from jobs.db.")

    if args.backfill_extract:
        backfilled = 0
        for job in storage.get_all_jobs():
            if len((job.description or "").strip()) >= 40 and (
                not job.years_required or not job.required_languages
            ):
                extracted = extract_offer_metadata(
                    description=job.description,
                    title=job.title,
                    source=job.source,
                )
                storage.update_job_enrichment(
                    url=job.url,
                    description=job.description,
                    language=job.language,
                    content_hash=job.content_hash,
                    easy_apply=extracted["easy_apply"],
                    years_required=extracted["years_required"],
                    required_languages=extracted["required_languages"],
                    language_levels=extracted["language_levels"],
                )
                backfilled += 1
        if backfilled:
            print(f"[extract] Backfilled structured fields on {backfilled} described job(s).")

    stale_days = (
        args.expire_stale_days
        if args.expire_stale_days is not None
        else config.storage.expire_stale_days
    )
    if stale_days is not None and stale_days > 0:
        expired = storage.expire_stale_jobs(stale_days)
        if expired:
            print(
                f"[lifecycle] Soft-expired {expired} stale offer(s) not seen in >= {stale_days} day(s)."
            )


def _run_scoring(config: SearchConfig, storage: JobStorage, stats: RunStats) -> None:
    all_new_jobs = storage.get_jobs_by_status(JobStatus.NEW.value)
    scoreable_jobs = [j for j in all_new_jobs if len((j.description or "").strip()) >= 40]
    awaiting_desc_count = len(all_new_jobs) - len(scoreable_jobs)

    if awaiting_desc_count > 0:
        print(
            f"[score] {awaiting_desc_count} NEW sitemap listing(s) do not have descriptions yet "
            "(run without --listing-only to fetch full descriptions before scoring)."
        )

    if not scoreable_jobs:
        return

    provider = resolve_llm_provider(config)
    print(f"[score] Scoring {len(scoreable_jobs)} NEW job(s) using provider='{provider}'...")
    try:
        cv_text = load_cv(config.cv_path)
    except (FileNotFoundError, ValueError) as exc:
        print(f"[warn] Skipping Stage 3 scoring: {exc}")
        return

    if provider == "heuristic":
        with storage.batch_transaction():
            for job in scoreable_jobs:
                score, reason = score_job(job, cv_text, config)
                new_status = (
                    JobStatus.SHORTLISTED.value
                    if score >= config.min_match_score
                    else JobStatus.REJECTED.value
                )
                storage.update_score(job.url, score, reason, new_status)
                if new_status == JobStatus.SHORTLISTED.value:
                    stats.shortlisted += 1
                else:
                    stats.rejected += 1
                print(f"  - [{score:>3}/100] {new_status:<11} | {job.company} — {job.title}")
        return

    workers = 1
    if config.scraper.concurrency != 1 and len(scoreable_jobs) > 1:
        workers = compute_concurrency_plan(
            config.scraper.concurrency,
            source_profile="llm_api",
            min_delay_sec=0.0,
            max_delay_sec=0.0,
            item_count=len(scoreable_jobs),
        ).max_workers
        if provider == "ollama":
            workers = min(workers, 2)

    if workers <= 1:
        for job in scoreable_jobs:
            score, reason = score_job(job, cv_text, config)
            new_status = (
                JobStatus.SHORTLISTED.value
                if score >= config.min_match_score
                else JobStatus.REJECTED.value
            )
            storage.update_score(job.url, score, reason, new_status)
            if new_status == JobStatus.SHORTLISTED.value:
                stats.shortlisted += 1
            else:
                stats.rejected += 1
            print(f"  - [{score:>3}/100] {new_status:<11} | {job.company} — {job.title}")
        return

    print(f"[score] Running {len(scoreable_jobs)} scoring call(s) across {workers} worker(s)...")
    with ThreadPoolExecutor(max_workers=workers) as ex:
        fut_to_job = {ex.submit(score_job, job, cv_text, config): job for job in scoreable_jobs}
        for fut in as_completed(fut_to_job):
            job = fut_to_job[fut]
            try:
                score, reason = fut.result()
            except Exception as exc:
                print(f"  - [error] {job.company} — {job.title}: {exc}")
                continue
            new_status = (
                JobStatus.SHORTLISTED.value
                if score >= config.min_match_score
                else JobStatus.REJECTED.value
            )
            storage.update_score(job.url, score, reason, new_status)
            if new_status == JobStatus.SHORTLISTED.value:
                stats.shortlisted += 1
            else:
                stats.rejected += 1
            print(f"  - [{score:>3}/100] {new_status:<11} | {job.company} — {job.title}")


def _run_letter_generation(config: SearchConfig, storage: JobStorage, stats: RunStats) -> None:
    shortlisted_jobs = storage.get_jobs_by_status(JobStatus.SHORTLISTED.value)
    if not shortlisted_jobs:
        print("[letters] No SHORTLISTED jobs waiting for motivation letters.")
        return

    provider = resolve_llm_provider(config)
    if provider == "heuristic":
        print(
            "[warn] Cannot generate motivation letters with provider='heuristic'. "
            "Copy .env.example to .env and configure GEMINI_API_KEY, OPENAI_API_KEY, "
            "ANTHROPIC_API_KEY, or OLLAMA_HOST."
        )
        return

    cv_text = load_cv(config.cv_path)
    print(f"[letters] Drafting {len(shortlisted_jobs)} letter(s) using provider='{provider}'...")

    workers = 1
    if config.scraper.concurrency != 1 and len(shortlisted_jobs) > 1:
        workers = compute_concurrency_plan(
            config.scraper.concurrency,
            source_profile="llm_api",
            min_delay_sec=0.0,
            max_delay_sec=0.0,
            item_count=len(shortlisted_jobs),
        ).max_workers
        if provider == "ollama":
            workers = min(workers, 2)

    if workers <= 1:
        for job in shortlisted_jobs:
            try:
                _, out_path = generate_motivation_letter(job, cv_text, config)
            except Exception as exc:
                print(f"  - [error] {job.company} — {job.title}: {exc}")
                continue
            storage.update_letter(job.url, str(out_path), status=JobStatus.DRAFTED.value)
            stats.drafted += 1
            print(f"  - [DRAFTED] ({job.language}) {out_path}")
        return

    print(f"[letters] Running {len(shortlisted_jobs)} draft(s) across {workers} worker(s)...")
    with ThreadPoolExecutor(max_workers=workers) as ex:
        fut_to_job = {
            ex.submit(generate_motivation_letter, job, cv_text, config): job
            for job in shortlisted_jobs
        }
        for fut in as_completed(fut_to_job):
            job = fut_to_job[fut]
            try:
                _, out_path = fut.result()
            except Exception as exc:
                print(f"  - [error] {job.company} — {job.title}: {exc}")
                continue
            storage.update_letter(job.url, str(out_path), status=JobStatus.DRAFTED.value)
            stats.drafted += 1
            print(f"  - [DRAFTED] ({job.language}) {out_path}")


def _print_status(storage: JobStorage) -> None:
    counts = storage.get_status_counts()
    cache_counts = storage.get_url_cache_counts()
    print("\n=== PIPELINE STATUS ===")
    if counts:
        ordered = ("NEW", "SHORTLISTED", "DRAFTED", "APPLIED", "REJECTED", "EXPIRED", "DUPLICATE")
        parts = [f"{s}={counts[s]}" for s in ordered if s in counts]
        print(f"DB totals:     {' | '.join(parts)}")
    else:
        print("DB totals:     (empty)")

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
        print("Tip: run 'python main.py --resume' to continue where this session stopped.")
    print("=======================\n")


def _run_standalone_excel_export(db_path: Path, excel_path: Path) -> int:
    if not db_path.exists():
        print(f"[export] No database found yet at {db_path}.")
        return 1
    storage = JobStorage(db_path)
    saved_xlsx, _ = storage.export_tracker(excel_path=excel_path, csv_path=None)
    total = sum(storage.get_status_counts().values())
    print(f"[export] Exported {total} job(s) to {saved_xlsx}")
    return 0


def _print_companies_table(config: SearchConfig) -> None:
    classes = list_company_classes()
    if not classes:
        print("[companies] No direct company scrapers discovered in scrapers/companies/sites/.")
        return
    overrides = config.company_overrides or {}
    header = f"{'Slug':<16} | {'Company':<16} | {'Adapter':<10} | {'Status':<8} | Careers URL"
    sep = f"{'-' * 16}-+-{'-' * 16}-+-{'-' * 10}-+-{'-' * 8}-+-{'-' * 36}"
    print(f"\n=== DIRECT COMPANY SCRAPERS ({len(classes)}) ===")
    print(header)
    print(sep)
    for cls in classes:
        meta = cls.meta
        ov = overrides.get(meta.slug)
        status = "disabled" if (ov is not None and not ov.enabled) else "enabled"
        print(
            f"{meta.slug:<16} | {meta.name:<16} | {meta.adapter:<10} | "
            f"{status:<8} | {meta.careers_url}"
        )
    print()


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = parse_args(argv)
    config = load_config(
        args.config,
        filters_path_override=args.filters,
        companies_path_override=args.companies,
    )
    if args.list_companies:
        _print_companies_table(config)
        return 0
    if args.status:
        db_path = Path(config.storage.db_path)
        if not db_path.exists():
            print(f"[status] No database found yet at {db_path}.")
            return 0
        _print_status(JobStorage(db_path))
        return 0
    excel_override_path: Optional[Path] = (
        None
        if args.export_excel is None
        else (
            Path(config.storage.excel_path)
            if args.export_excel == "__DEFAULT__"
            else Path(args.export_excel)
        )
    )
    has_pipeline_flags = any(
        (
            args.source is not None,
            bool(args.company),
            args.resume,
            args.fresh,
            args.skip_score,
            args.skip_scrape,
            args.generate_letters,
            args.prune_non_matching,
            args.remove_duplicates,
            args.backfill_extract,
            args.reset_db,
            args.dry_run,
            args.keyword is not None,
            args.max_pages is not None,
            args.max_jobs is not None,
            args.listing_only,
            args.fetch_details,
            args.export_tracker,
        )
    )
    if excel_override_path is not None and not has_pipeline_flags:
        return _run_standalone_excel_export(Path(config.storage.db_path), excel_override_path)
    if config.filters_path:
        print(f"[filters] Loaded shared filters from {config.filters_path}")
    company_filter: list[str] = []
    for raw_item in args.company or []:
        for part in str(raw_item).split(","):
            slug = part.strip().lower()
            if slug and slug not in company_filter:
                company_filter.append(slug)
    if company_filter:
        config.company_filter = company_filter
    stats = RunStats()

    storage: Optional[JobStorage] = None
    existing_jobs: list[JobOffer] = []
    db_path = Path(config.storage.db_path)

    if args.reset_db:
        if args.dry_run:
            print("[dry-run] Ignoring --reset-db in dry-run mode (no files deleted).")
        else:
            backup_dir = db_path.parent / "output" / "backups"
            backup_path = JobStorage.reset_database(
                db_path,
                excel_path=config.storage.excel_path,
                csv_path=config.storage.csv_path,
                backup_dir=backup_dir,
            )
            if backup_path is not None:
                print(f"[reset] Backed up previous DB to {backup_path}")
            print(f"[reset] Reset {db_path} and tracker files.")

    if args.dry_run:
        if db_path.exists():
            existing_jobs = JobStorage(db_path).get_all_jobs()
            print(f"[dry-run] Loaded {len(existing_jobs)} existing jobs from {db_path} for dedup check (no writes).")
        else:
            print(f"[dry-run] No existing {db_path} yet; checking within-run deduplication only.")
    else:
        storage = JobStorage(db_path)
        existing_jobs = storage.get_all_jobs()

    listing_only: Optional[bool] = None
    if args.fetch_details:
        listing_only = False
    elif args.listing_only:
        listing_only = True

    if args.sequential:
        config.scraper.parallel_sources = False
        config.scraper.concurrency = 1
        config.scraper.rate_limiter = None
    elif args.workers is not None:
        try:
            config.scraper.concurrency = parse_concurrency_setting(args.workers)
        except ValueError as exc:
            print(f"[error] {exc}")
            return 2
        config.scraper.rate_limiter = (
            HostRateLimiterRegistry() if config.scraper.concurrency != 1 else None
        )
    else:
        config.scraper.rate_limiter = (
            HostRateLimiterRegistry() if config.scraper.concurrency != 1 else None
        )

    explicit_source = args.source
    effective_source = explicit_source if explicit_source is not None else "all"
    if effective_source == "boards":
        active_sources = [s for s in config.sources if s in BOARD_SOURCES] or list(BOARD_SOURCES)
    elif effective_source == "all":
        active_sources = (
            ["companies"]
            if company_filter
            else [s for s in config.sources if s in SCRAPERS]
        )
    else:
        active_sources = [effective_source]
    if "companies" in active_sources and config.companies_path:
        print(f"[companies] Loaded company overrides from {config.companies_path}")

    checkpoint: Optional[RunCheckpoint] = None
    cached_skip_urls: set[str] = set()
    skipped_done_sources: list[str] = []
    if not args.dry_run and not args.skip_scrape and storage is not None:
        if not args.ignore_cache and config.scraper.url_cache_ttl_days > 0:
            cached_skip_urls = storage.get_cached_skip_urls(config.scraper.url_cache_ttl_days)
            if cached_skip_urls:
                print(
                    f"[cache] Loaded {len(cached_skip_urls)} cached FILTERED/404 URL(s) "
                    f"(TTL={config.scraper.url_cache_ttl_days}d; --ignore-cache to re-check)."
                )

        if args.resume:
            unfinished = storage.get_latest_unfinished_session()
            if unfinished is not None:
                session_id = unfinished["session_id"]
                if explicit_source is None and not company_filter and unfinished["sources"]:
                    active_sources = [s for s in unfinished["sources"] if s in SCRAPERS]
                storage.update_scrape_session(session_id, status="RUNNING", pause_reason="")
                checkpoint = RunCheckpoint(storage, session_id, resumed=True)
                remaining_sources: list[str] = []
                for src in active_sources:
                    if checkpoint.is_source_done(src):
                        skipped_done_sources.append(src)
                    else:
                        remaining_sources.append(src)
                if skipped_done_sources:
                    print(
                        f"[resume] Resuming session {session_id} — skipping completed source(s): "
                        f"{', '.join(skipped_done_sources)}"
                    )
                else:
                    print(f"[resume] Resuming session {session_id} ({', '.join(remaining_sources)})")
                active_sources = remaining_sources
            else:
                print("[resume] No unfinished session found — starting a new session.")
        else:
            unfinished = storage.get_latest_unfinished_session()
            if unfinished is not None:
                if args.fresh:
                    storage.update_scrape_session(
                        unfinished["session_id"],
                        status="ABANDONED",
                        pause_reason="Replaced by --fresh run",
                    )
                else:
                    print(
                        f"[resume] Tip: unfinished session {unfinished['session_id']} exists "
                        "(use --resume to continue, or --status to inspect)."
                    )

        if checkpoint is None and active_sources:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            session_id = f"{stamp}_{uuid.uuid4().hex[:6]}"
            storage.create_scrape_session(
                session_id,
                active_sources,
                options={
                    "max_pages": args.max_pages,
                    "max_jobs": args.max_jobs,
                    "keyword": args.keyword,
                    "listing_only": listing_only,
                },
            )
            checkpoint = RunCheckpoint(storage, session_id, resumed=False)

    config.scraper.checkpoint = checkpoint
    config.scraper.active_sources_count = (
        len(active_sources)
        if (len(active_sources) > 1 and config.scraper.parallel_sources)
        else 1
    )
    source_label = ",".join(active_sources) if active_sources else (
        ",".join(skipped_done_sources) if skipped_done_sources else "none"
    )

    scraped_offers: list[JobOffer] = []
    stopped_reasons: list[str] = []
    streamed_urls: set[str] = set()
    persist_lock = threading.Lock()
    stop_event = threading.Event()
    stop_msg_lock = threading.Lock()
    eff_offline_wait = (
        max(0.0, float(args.offline_wait))
        if args.offline_wait is not None
        else max(0.0, float(config.scraper.offline_wait_sec))
    )
    network_guard = (
        NetworkGuard(
            offline_wait_sec=eff_offline_wait,
            stop_event=stop_event,
        )
        if not args.dry_run
        else None
    )
    config.scraper.network_guard = network_guard
    offer_queue: queue.Queue[Optional[JobOffer]] = queue.Queue()
    writer_exc: list[BaseException] = []
    last_checkpoint = {"count": 0}
    dedup_index = DedupIndex(existing_jobs)
    known_described_urls = {
        canonicalize_url(j.url)
        for j in existing_jobs
        if len((j.description or "").strip()) >= 40
    }
    existing_undescribed_by_url = {
        canonicalize_url(j.url): j
        for j in existing_jobs
        if len((j.description or "").strip()) < 40
    }

    def _request_stop(trigger: str) -> None:
        with stop_msg_lock:
            if stop_event.is_set():
                return
            stop_event.set()
        print(
            f"\n[!] Stop requested ({trigger}) — finishing in-flight request(s) and saving progress... "
            "(Press Ctrl+C again to force quit.)"
        )

    def _db_writer_loop() -> None:
        if storage is None:
            return
        try:
            while True:
                first = offer_queue.get()
                if first is None:
                    return
                batch: list[JobOffer] = [first]
                saw_sentinel = False
                while len(batch) < 64:
                    try:
                        nxt = offer_queue.get_nowait()
                    except queue.Empty:
                        break
                    if nxt is None:
                        saw_sentinel = True
                        break
                    batch.append(nxt)

                with persist_lock:
                    with storage.batch_transaction():
                        for job in batch:
                            _persist_or_enrich_offer(
                                job,
                                storage=storage,
                                dedup_index=dedup_index,
                                existing_undescribed_by_url=existing_undescribed_by_url,
                                known_described_urls=known_described_urls,
                                fuzzy_threshold=config.dedup.fuzzy_threshold,
                                stats=stats,
                            )
                            streamed_urls.add(job.url)
                    if len(streamed_urls) - last_checkpoint["count"] >= 50:
                        last_checkpoint["count"] = len(streamed_urls)
                        print(
                            f"[checkpoint] Committed {len(streamed_urls)} streamed offer(s) "
                            f"(new={stats.new}, dups={stats.total_duplicates}) to SQLite."
                        )

                if saw_sentinel:
                    return
        except BaseException as exc:
            writer_exc.append(exc)

    def _on_streamed_offer(job: JobOffer) -> None:
        if args.dry_run or storage is None:
            return
        offer_queue.put(job)

    def _run_one_source(src: str) -> tuple[list[JobOffer], Optional[str]]:
        if stop_event.is_set():
            return [], None
        scraper = SCRAPERS[src]()
        if hasattr(scraper, "set_stop_event"):
            scraper.set_stop_event(stop_event)
        if not args.dry_run and storage is not None and hasattr(scraper, "configure_incremental"):
            with persist_lock:
                known_snapshot = set(known_described_urls)
            inc_kwargs: dict[str, object] = {
                "known_described_urls": known_snapshot,
                "on_offer": _on_streamed_offer,
            }
            try:
                sig_params = inspect.signature(scraper.configure_incremental).parameters
            except (TypeError, ValueError):
                sig_params = {}
            accepts_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values()
            )
            if accepts_var_kw or "cached_skip_urls" in sig_params:
                inc_kwargs["cached_skip_urls"] = cached_skip_urls
            if accepts_var_kw or "on_url_outcome" in sig_params:
                inc_kwargs["on_url_outcome"] = (
                    lambda url, outcome, reason="": storage.record_url_outcome(
                        url, src, outcome, reason=reason
                    )
                )
            if accepts_var_kw or "checkpoint" in sig_params:
                inc_kwargs["checkpoint"] = checkpoint
            scraper.configure_incremental(**inc_kwargs)
        try:
            offers = scraper.scrape(
                config=config,
                max_pages=args.max_pages,
                max_jobs=args.max_jobs,
                keyword_override=args.keyword,
                listing_only=listing_only,
            )
            if (
                checkpoint is not None
                and not stop_event.is_set()
                and not (network_guard is not None and network_guard.offline_aborted)
            ):
                checkpoint.mark_source_done(src)
            return list(offers), None
        except ScrapingCancelledError:
            return [], None
        except NetworkOfflineError as exc:
            partial = list(exc.partial_offers)
            stop_msg = f"[{src}] Paused due to internet outage: {exc.reason}"
            print(
                f"\n[!] SCRAPING PAUSED ({src}) — INTERNET OFFLINE\n"
                f"    Reason: {exc.reason}\n"
                f"    Kept {len(partial)} offer(s) collected before disconnect.\n"
            )
            return partial, stop_msg
        except HumanInterventionRequiredError as exc:
            partial = list(exc.partial_offers)
            kept = len(partial)
            stop_msg = f"[{src}] Human intervention required: {exc.reason} ({exc.url})"
            print(
                f"\n[!] SCRAPING PAUSED ({src}) — HUMAN INTERVENTION REQUIRED\n"
                f"    Reason: {exc.reason}\n"
                f"    URL:    {exc.url}\n"
                f"    Kept {kept} offer(s) collected before the pause.\n"
            )
            return partial, stop_msg

    def _run_stage1_and_stage2() -> int:
        nonlocal scraped_offers, stopped_reasons
        writer_thread: Optional[threading.Thread] = None
        if not args.skip_scrape:
            prev_handlers: dict[int, object] = {}
            on_main_thread = threading.current_thread() is threading.main_thread()
            if on_main_thread:
                def _handle_stop_signal(signum: int, frame: object) -> None:
                    if not stop_event.is_set():
                        _request_stop("Ctrl+C")
                    else:
                        print("\n[!] Force quit requested.")
                        raise KeyboardInterrupt()

                for sig_name in ("SIGINT", "SIGTERM"):
                    sig = getattr(signal, sig_name, None)
                    if sig is None:
                        continue
                    try:
                        prev_handlers[sig] = signal.getsignal(sig)
                        signal.signal(sig, _handle_stop_signal)
                    except (ValueError, OSError):
                        pass

            if _is_windows_tty():
                print("[info] Press 'q' or Ctrl+C anytime to stop scraping gracefully and save progress.")
            else:
                print("[info] Press Ctrl+C anytime to stop scraping gracefully and save progress.")

            if not args.dry_run and storage is not None:
                writer_thread = threading.Thread(
                    target=_db_writer_loop,
                    name="db-writer",
                    daemon=True,
                )
                writer_thread.start()

            if len(active_sources) > 1 and config.scraper.parallel_sources:
                pool_workers = len(active_sources)
                worker_label = (
                    "auto-adaptive workers/source"
                    if config.scraper.concurrency == "auto"
                    else f"up to {config.scraper.concurrency} worker(s)/source"
                )
                print(
                    f"[parallel] Running {len(active_sources)} source(s) concurrently "
                    f"({source_label}) with {worker_label}..."
                )
            else:
                pool_workers = 1

            if not active_sources:
                print("[resume] All sources in this session are already completed.")
            else:
                ex = ThreadPoolExecutor(max_workers=pool_workers)
                futures = {src: ex.submit(_run_one_source, src) for src in active_sources}
                forced_quit = False
                try:
                    pending = set(futures.values())
                    while pending:
                        _, pending = wait(pending, timeout=0.2)
                        if pending and not stop_event.is_set() and _poll_stop_keypress():
                            _request_stop("key 'q'")
                    ex.shutdown(wait=True)
                except KeyboardInterrupt:
                    forced_quit = True
                    stop_event.set()
                    for fut in futures.values():
                        fut.cancel()
                    ex.shutdown(wait=False, cancel_futures=True)
                    stopped_reasons.append("Interrupted by user (partial progress saved)")
                    print("\n[!] Interrupted by user — saving collected progress...")
                finally:
                    if writer_thread is not None:
                        offer_queue.put(None)
                        writer_thread.join()
                    if on_main_thread:
                        for sig, prev in prev_handlers.items():
                            try:
                                signal.signal(sig, prev)  # type: ignore[arg-type]
                            except (ValueError, OSError):
                                pass

                if writer_exc:
                    raise writer_exc[0]

                for src in active_sources:
                    fut = futures[src]
                    if not fut.done() or fut.cancelled():
                        continue
                    offers, stop_msg = fut.result()
                    if offers:
                        scraped_offers.extend(offers)
                    if stop_msg:
                        stopped_reasons.append(stop_msg)

                if stop_event.is_set() and not forced_quit:
                    stopped_reasons.append("Stopped by user (partial progress saved)")

            if writer_thread is not None and not active_sources:
                offer_queue.put(None)
                writer_thread.join()
                if on_main_thread:
                    for sig, prev in prev_handlers.items():
                        try:
                            signal.signal(sig, prev)  # type: ignore[arg-type]
                        except (ValueError, OSError):
                            pass

            if stopped_reasons:
                stats.stopped_reason = " | ".join(stopped_reasons)
            if checkpoint is not None:
                if stop_event.is_set() or stopped_reasons or (
                    network_guard is not None and network_guard.offline_aborted
                ):
                    checkpoint.mark_paused(stats.stopped_reason or "Stopped by user")
                    print(
                        f"[resume] Progress checkpointed (session {checkpoint.session_id}). "
                        "Run 'python main.py --resume' anytime to continue."
                    )
                else:
                    checkpoint.mark_completed()
            if not stop_event.is_set() and not scraped_offers and not streamed_urls and stopped_reasons and not (
                args.generate_letters or args.remove_duplicates or args.prune_non_matching
            ):
                if not args.dry_run and storage is not None:
                    storage.log_run(stats, source=source_label)
                return 2

        if streamed_urls:
            scraped_offers = [
                o for o in scraped_offers if canonicalize_url(o.url) not in streamed_urls
            ]

        # Stage 2: 3-Layer Deduplication & Persistence
        if args.dry_run:
            stats.fetched += len(scraped_offers)
            deduped = deduplicate_batch(
                scraped_offers,
                existing_jobs,
                fuzzy_threshold=config.dedup.fuzzy_threshold,
            )
            for _, res in deduped:
                if res.is_duplicate:
                    _record_dedup_stat(stats, res.layer)
                else:
                    stats.new += 1
            _print_dry_run_preview(deduped)
            _print_summary(stats, dry_run=True, min_score=config.min_match_score)
            return 0

        assert storage is not None
        if scraped_offers:
            with storage.batch_transaction():
                for job in scraped_offers:
                    _persist_or_enrich_offer(
                        job,
                        storage=storage,
                        dedup_index=dedup_index,
                        existing_undescribed_by_url=existing_undescribed_by_url,
                        known_described_urls=known_described_urls,
                        fuzzy_threshold=config.dedup.fuzzy_threshold,
                        stats=stats,
                    )

        if stop_event.is_set():
            print("[stop] Stopped by user — saved collected offers to DB (skipped scoring/letters).")
        else:
            _run_maintenance(args, config, storage)
            if not args.skip_score:
                _run_scoring(config, storage, stats)
            else:
                print("[score] Skipped Stage 2 CV scoring (--catch-only / --skip-score).")
            if args.generate_letters:
                _run_letter_generation(config, storage, stats)

        storage.log_run(stats, source=source_label)
        if excel_override_path is not None and not args.no_export and not args.export_tracker:
            xlsx_path, _ = storage.export_tracker(
                excel_path=excel_override_path,
                csv_path=None,
            )
            print(f"[export] Exported Excel tracker to {xlsx_path}")
        else:
            should_export = (
                True
                if args.export_tracker
                else (False if args.no_export else bool(config.storage.export_tracker))
            )
            if should_export:
                xlsx_path, csv_path = storage.export_tracker(
                    excel_path=config.storage.excel_path,
                    csv_path=config.storage.csv_path,
                )
                print(f"[export] Updated {xlsx_path} and {csv_path}")
            else:
                print(
                    "[export] Skipped Excel/CSV export (disabled; pass --export-excel or --export-tracker to generate)."
                )
        _print_summary(
            stats,
            dry_run=False,
            min_score=config.min_match_score,
            status_counts=storage.get_status_counts(),
        )
        return 0

    if not args.dry_run and storage is not None:
        with storage.session():
            return _run_stage1_and_stage2()
    return _run_stage1_and_stage2()


if __name__ == "__main__":
    raise SystemExit(main())
