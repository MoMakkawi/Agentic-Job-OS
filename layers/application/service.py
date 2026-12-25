"""Layer 3 service — Application prep (motivation letters for shortlisted offers)."""

from __future__ import annotations

from concurrent.futures import CancelledError, ThreadPoolExecutor, wait
import threading
import time
from typing import Optional

from layers.application.letters import generate_motivation_letter
from layers.scoring.heuristic import load_cv
from layers.scraping.utils.concurrency import compute_concurrency_plan
from shared.control import RunCancelledError, is_force_stop_requested, is_stop_requested
from shared.db import JobStorage
from shared.llm import resolve_llm_provider
from shared.logging import get_logger, log_event
from shared.models import JobStatus, RunStats, SearchConfig

logger = get_logger("application")


def run_letter_generation(
    config: SearchConfig,
    storage: JobStorage,
    stats: RunStats,
    *,
    stop_event: Optional[threading.Event] = None,
) -> None:
    shortlisted_jobs = storage.get_jobs_by_status(JobStatus.SHORTLISTED.value)
    if not shortlisted_jobs:
        logger.info("No SHORTLISTED jobs waiting for motivation letters.")
        return

    provider = resolve_llm_provider(config)
    if provider == "heuristic":
        logger.warning(
            "Cannot generate motivation letters with provider='heuristic'. "
            "Copy .env.example to .env and configure GEMINI_API_KEY, OPENAI_API_KEY, "
            "ANTHROPIC_API_KEY, or OLLAMA_HOST."
        )
        return

    cv_cache: dict[str, str] = {}

    def _cv_for(job_lang: str) -> str:
        key = (job_lang or "").strip().lower()
        target = (config.cv_paths.get(key) if config.cv_paths else None) or config.cv_path
        if target not in cv_cache:
            cv_cache[target] = load_cv(target)
        return cv_cache[target]

    # Ensure at least the default CV exists before launching workers.
    _cv_for("")
    logger.info("Drafting %d letter(s) using provider='%s'", len(shortlisted_jobs), provider)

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
            if is_stop_requested(stop_event):
                logger.info("[stop] Stopped drafting letters early — drafted %d/%d.", stats.drafted, len(shortlisted_jobs))
                break
            try:
                _, out_path = generate_motivation_letter(job, _cv_for(job.language), config)
            except RunCancelledError:
                logger.info("[stop] Cancelled drafting %s — %s.", job.company, job.title)
                break
            except Exception as exc:
                if is_stop_requested(stop_event):
                    break
                logger.error("Failed to draft %s — %s: %s", job.company, job.title, exc)
                continue
            storage.update_letter(job.url, str(out_path), status=JobStatus.DRAFTED.value)
            stats.drafted += 1
            log_event(logger, 20, f"Drafted ({job.language}) {out_path}", company=job.company, title=job.title, path=str(out_path))
        return

    logger.info("Running %d draft(s) across %d worker(s)", len(shortlisted_jobs), workers)
    ex = ThreadPoolExecutor(max_workers=workers)
    fut_to_job = {
        ex.submit(generate_motivation_letter, job, _cv_for(job.language), config): job
        for job in shortlisted_jobs
    }
    pending = set(fut_to_job.keys())
    aborted_early = False
    stopped = False
    stop_deadline: Optional[float] = None
    try:
        while pending:
            finished, pending = wait(pending, timeout=0.2)
            for fut in finished:
                job = fut_to_job[fut]
                try:
                    _, out_path = fut.result()
                except (RunCancelledError, CancelledError):
                    stopped = True
                    continue
                except Exception as exc:
                    if is_stop_requested(stop_event):
                        stopped = True
                        continue
                    logger.error("Failed to draft %s — %s: %s", job.company, job.title, exc)
                    continue
                storage.update_letter(job.url, str(out_path), status=JobStatus.DRAFTED.value)
                stats.drafted += 1
                log_event(logger, 20, f"Drafted ({job.language}) {out_path}", company=job.company, title=job.title, path=str(out_path))
            if pending and is_stop_requested(stop_event):
                stopped = True
                for fut in list(pending):
                    fut.cancel()
                if is_force_stop_requested():
                    aborted_early = True
                    break
                if stop_deadline is None:
                    stop_deadline = time.monotonic() + 3.0
                elif time.monotonic() >= stop_deadline:
                    aborted_early = True
                    break
    finally:
        ex.shutdown(wait=not aborted_early and not stopped, cancel_futures=True)


class ApplicationService:
    """Reusable facade called by both the CLI and the future Dashboard."""

    def __init__(self, config: SearchConfig, storage: JobStorage) -> None:
        self.config = config
        self.storage = storage

    def draft_letters(self, *, stop_event: Optional[threading.Event] = None) -> RunStats:
        stats = RunStats()
        with self.storage.session():
            run_letter_generation(self.config, self.storage, stats, stop_event=stop_event)
        return stats
