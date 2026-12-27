"""Layer 1 service — Scraping, 3-layer deduplication, checkpoint resume, and async DB writer."""

from __future__ import annotations

import inspect
import os
import queue
import signal
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from layers.scraping.base import (
    HumanInterventionRequiredError,
    NetworkOfflineError,
    ScrapingCancelledError,
)
from layers.scraping.boards.ats_boards import ATSBoardsScraper
from layers.scraping.boards.glassdoor import GlassdoorScraper
from layers.scraping.boards.hellowork import HelloWorkScraper
from layers.scraping.boards.jobteaser import JobTeaserScraper
from layers.scraping.boards.startupmap import StartupMapScraper
from layers.scraping.boards.stationf import StationFScraper
from layers.scraping.boards.welcometothejungle import WelcomeToTheJungleScraper
from layers.scraping.companies import CompanySitesScraper, list_company_classes
from layers.scraping.utils.checkpoint import NetworkGuard, RunCheckpoint
from layers.scraping.utils.concurrency import HostRateLimiterRegistry, parse_concurrency_setting
from layers.scraping.utils.dedup import (
    DedupIndex,
    canonicalize_url,
    compute_content_hash,
    deduplicate_batch,
    detect_language,
)
from shared.control import (
    get_active_controller,
    is_windows_tty as _shared_is_windows_tty,
    poll_stop_keypress as _shared_poll_stop_keypress,
)
from shared.db import JobStorage
from shared.models import JobOffer, JobStatus, RunStats, SearchConfig

BOARD_SOURCES = ("hellowork", "jobteaser", "welcometothejungle", "startupmap", "stationf", "glassdoor")

SCRAPERS: dict[str, type] = {
    "hellowork": HelloWorkScraper,
    "glassdoor": GlassdoorScraper,
    "ats_boards": ATSBoardsScraper,
    "jobteaser": JobTeaserScraper,
    "welcometothejungle": WelcomeToTheJungleScraper,
    "startupmap": StartupMapScraper,
    "stationf": StationFScraper,
    "companies": CompanySitesScraper,
}


def print_companies_table(config: SearchConfig) -> None:
    classes = list_company_classes()
    if not classes:
        print("[companies] No direct company scrapers discovered in layers/scraping/companies/sites/.")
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


def print_summary(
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
            ordered = (
                "NEW", "CLEANED", "SCORED", "SHORTLISTED", "DRAFTED",
                "APPLIED", "FILTERED_OUT", "REJECTED", "DUPLICATE",
            )
            parts = [f"{s}={status_counts[s]}" for s in ordered if s in status_counts]
            if parts:
                print(f"DB totals:           {' | '.join(parts)}")
    if stats.stopped_reason:
        print(f"Stopped early:       {stats.stopped_reason}")
    print("===================\n")


def print_dry_run_preview(deduped: list) -> None:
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
    return _shared_is_windows_tty()


def _poll_stop_keypress() -> Optional[str]:
    return _shared_poll_stop_keypress()


def _record_dedup_stat(stats: RunStats, layer: Optional[str]) -> None:
    if layer == "url":
        stats.duplicates_url += 1
    elif layer == "composite":
        stats.duplicates_composite += 1
    elif layer == "fuzzy":
        stats.duplicates_fuzzy += 1


def persist_or_enrich_offer(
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
            reset_filtered_status=True,
        )
        dedup_index.remove_url(job.url)
        res = dedup_index.check(job, fuzzy_threshold=fuzzy_threshold)
        if res.is_duplicate:
            if res.matched_url:
                storage.touch_seen(res.matched_url)
            if existing_row.status in (JobStatus.NEW.value, JobStatus.FILTERED_OUT.value):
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
                if existing_row.status in (JobStatus.NEW.value, JobStatus.FILTERED_OUT.value)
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
    known_described_urls.add(job.url)
    if has_desc:
        existing_undescribed_by_url.pop(job.url, None)
    stats.fetched += 1


def run_scrape_pipeline(
    config: SearchConfig,
    *,
    storage: Optional[JobStorage],
    existing_jobs: list[JobOffer],
    source: Optional[str] = None,
    company_filter: Optional[list[str]] = None,
    dry_run: bool = False,
    skip_scrape: bool = False,
    skip_score: bool = False,
    generate_letters: bool = False,
    resume: bool = False,
    fresh: bool = False,
    ignore_cache: bool = False,
    offline_wait: Optional[float] = None,
    max_pages: Optional[int] = None,
    max_jobs: Optional[int] = None,
    keyword_override: Optional[str] = None,
    sequential: bool = False,
    workers: Optional[str] = None,
    export_tracker: bool = False,
    no_export: bool = False,
    excel_override_path: Optional[Path] = None,
    scrapers_registry: Optional[dict[str, type]] = None,
    post_score_hook: Optional[Callable[[SearchConfig, JobStorage, RunStats], None]] = None,
    post_letters_hook: Optional[Callable[[SearchConfig, JobStorage, RunStats], None]] = None,
) -> int:
    """Execute Layer 1 scraping + 3-layer dedup + optional post-scrape scoring/letters/export."""
    active_scrapers = scrapers_registry if scrapers_registry is not None else SCRAPERS
    stats = RunStats()
    company_filter = list(company_filter or [])
    if company_filter:
        config.company_filter = company_filter

    if sequential:
        config.scraper.parallel_sources = False
        config.scraper.concurrency = 1
        config.scraper.rate_limiter = None
    elif workers is not None:
        try:
            config.scraper.concurrency = parse_concurrency_setting(workers)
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

    effective_source = source if source is not None else "all"
    if effective_source == "boards":
        active_sources = [s for s in config.sources if s in BOARD_SOURCES] or list(BOARD_SOURCES)
    elif effective_source == "all":
        active_sources = (
            ["companies"]
            if company_filter
            else [s for s in config.sources if s in active_scrapers]
        )
    else:
        active_sources = [effective_source]
    if "companies" in active_sources and config.companies_path:
        print(f"[companies] Loaded company overrides from {config.companies_path}")

    checkpoint: Optional[RunCheckpoint] = None
    cached_skip_urls: set[str] = set()
    skipped_done_sources: list[str] = []
    if not dry_run and not skip_scrape and storage is not None:
        if not ignore_cache and config.scraper.url_cache_ttl_days > 0:
            cached_skip_urls = storage.get_cached_skip_urls(config.scraper.url_cache_ttl_days)
            if cached_skip_urls:
                print(
                    f"[cache] Loaded {len(cached_skip_urls)} cached FILTERED/404 URL(s) "
                    f"(TTL={config.scraper.url_cache_ttl_days}d; --ignore-cache to re-check)."
                )

        if resume:
            unfinished = storage.get_latest_unfinished_session()
            if unfinished is not None:
                session_id = unfinished["session_id"]
                if source is None and not company_filter and unfinished["sources"]:
                    active_sources = [s for s in unfinished["sources"] if s in active_scrapers]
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
                if fresh:
                    storage.update_scrape_session(
                        unfinished["session_id"],
                        status="ABANDONED",
                        pause_reason="Replaced by --fresh run",
                    )
                else:
                    print(
                        f"[resume] Tip: unfinished session {unfinished['session_id']} exists "
                        "(use --resume to continue, or `python main.py track status` to inspect)."
                    )

        if checkpoint is None and active_sources:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            session_id = f"{stamp}_{uuid.uuid4().hex[:6]}"
            storage.create_scrape_session(
                session_id,
                active_sources,
                options={
                    "max_pages": max_pages,
                    "max_jobs": max_jobs,
                    "keyword": keyword_override,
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
    ctrl = get_active_controller()
    stop_event = ctrl.stop_event if ctrl is not None else threading.Event()
    stop_msg_lock = threading.Lock()
    eff_offline_wait = (
        max(0.0, float(offline_wait))
        if offline_wait is not None
        else max(0.0, float(config.scraper.offline_wait_sec))
    )
    network_guard = (
        NetworkGuard(offline_wait_sec=eff_offline_wait, stop_event=stop_event)
        if not dry_run
        else None
    )
    config.scraper.network_guard = network_guard
    offer_queue: queue.Queue[Optional[JobOffer]] = queue.Queue()
    writer_exc: list[BaseException] = []
    last_checkpoint = {"count": 0}
    dedup_index = DedupIndex(existing_jobs)
    known_described_urls = {
        canon
        for j in existing_jobs
        if (canon := canonicalize_url(j.url))
    }
    existing_undescribed_by_url = {
        canonicalize_url(j.url): j
        for j in existing_jobs
        if len((j.description or "").strip()) < 40
    }

    def _request_stop(trigger: str) -> None:
        if ctrl is not None:
            ctrl.request_stop(trigger)
            return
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
                            persist_or_enrich_offer(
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
        if dry_run or storage is None:
            return
        offer_queue.put(job)

    def _run_one_source(src: str) -> tuple[list[JobOffer], Optional[str]]:
        if stop_event.is_set():
            return [], None
        scraper = active_scrapers[src]()
        if hasattr(scraper, "set_stop_event"):
            scraper.set_stop_event(stop_event)
        if hasattr(scraper, "configure_incremental"):
            with persist_lock:
                known_snapshot = set(known_described_urls)
            try:
                sig_params = inspect.signature(scraper.configure_incremental).parameters
            except (TypeError, ValueError):
                sig_params = {}
            accepts_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values()
            )
            if not dry_run and storage is not None:
                inc_kwargs: dict[str, object] = {
                    "known_described_urls": known_snapshot,
                    "on_offer": _on_streamed_offer,
                }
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
            elif dry_run and known_snapshot:
                scraper.configure_incremental(known_described_urls=known_snapshot)
        try:
            offers = scraper.scrape(
                config=config,
                max_pages=max_pages,
                max_jobs=max_jobs,
                keyword_override=keyword_override,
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
            stop_msg = f"[{src}] Human intervention required: {exc.reason} ({exc.url})"
            print(
                f"\n[!] SCRAPING PAUSED ({src}) — HUMAN INTERVENTION REQUIRED\n"
                f"    Reason: {exc.reason}\n"
                f"    URL:    {exc.url}\n"
                f"    Kept {len(partial)} offer(s) collected before the pause.\n"
            )
            return partial, stop_msg

    def _execute() -> int:
        nonlocal scraped_offers, stopped_reasons
        writer_thread: Optional[threading.Thread] = None
        if not skip_scrape:
            prev_handlers: dict[int, object] = {}
            on_main_thread = threading.current_thread() is threading.main_thread()
            use_local_signals = on_main_thread and ctrl is None
            if use_local_signals:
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

            if ctrl is None:
                if _is_windows_tty():
                    print("[info] Press Ctrl+S, 'q', or Ctrl+C anytime to stop scraping gracefully and save progress.")
                else:
                    print("[info] Press Ctrl+C anytime to stop scraping gracefully and save progress.")

            if not dry_run and storage is not None:
                writer_thread = threading.Thread(target=_db_writer_loop, name="db-writer", daemon=True)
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
                        if ctrl is not None and ctrl.force_event.is_set():
                            forced_quit = True
                            for fut in futures.values():
                                fut.cancel()
                            ex.shutdown(wait=False, cancel_futures=True)
                            stopped_reasons.append("Force-stopped by user (partial progress saved)")
                            break
                        if pending and not stop_event.is_set() and ctrl is None:
                            trigger = _poll_stop_keypress()
                            if trigger:
                                _request_stop(trigger)
                    if not forced_quit:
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
                    if use_local_signals:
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
                if use_local_signals:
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
                        "Run 'python main.py scrape --resume' anytime to continue."
                    )
                else:
                    checkpoint.mark_completed()
            if not stop_event.is_set() and not scraped_offers and not streamed_urls and stopped_reasons and not generate_letters:
                if not dry_run and storage is not None:
                    storage.log_run(stats, source=source_label)
                return 2

        if streamed_urls:
            scraped_offers = [
                o for o in scraped_offers if canonicalize_url(o.url) not in streamed_urls
            ]

        if dry_run:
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
            print_dry_run_preview(deduped)
            print_summary(stats, dry_run=True, min_score=config.min_match_score)
            return 0

        assert storage is not None
        if scraped_offers:
            with storage.batch_transaction():
                for job in scraped_offers:
                    persist_or_enrich_offer(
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
            if not skip_score and post_score_hook is not None:
                post_score_hook(config, storage, stats)
            elif skip_score:
                print("[score] Skipped scoring (--catch-only / --skip-score).")
            if generate_letters and post_letters_hook is not None:
                post_letters_hook(config, storage, stats)

        storage.log_run(stats, source=source_label)
        if excel_override_path is not None and not no_export and not export_tracker:
            xlsx_path, _ = storage.export_tracker(excel_path=excel_override_path, csv_path=None)
            print(f"[export] Exported Excel tracker to {xlsx_path}")
        else:
            should_export = (
                True
                if export_tracker
                else (False if no_export else bool(config.storage.export_tracker))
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
        print_summary(
            stats,
            dry_run=False,
            min_score=config.min_match_score,
            status_counts=storage.get_status_counts(),
        )
        return 0

    if not dry_run and storage is not None:
        with storage.session():
            return _execute()
    return _execute()
