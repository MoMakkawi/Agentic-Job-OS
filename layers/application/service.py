"""Layer 3 service — Application prep (motivation letters for shortlisted offers)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed

from layers.application.letters import generate_motivation_letter
from layers.scoring.heuristic import load_cv
from layers.scraping.utils.concurrency import compute_concurrency_plan
from shared.db import JobStorage
from shared.llm import resolve_llm_provider
from shared.logging import get_logger, log_event
from shared.models import JobStatus, RunStats, SearchConfig

logger = get_logger("application")


def run_letter_generation(config: SearchConfig, storage: JobStorage, stats: RunStats) -> None:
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
            try:
                _, out_path = generate_motivation_letter(job, _cv_for(job.language), config)
            except Exception as exc:
                logger.error("Failed to draft %s — %s: %s", job.company, job.title, exc)
                continue
            storage.update_letter(job.url, str(out_path), status=JobStatus.DRAFTED.value)
            stats.drafted += 1
            log_event(logger, 20, f"Drafted ({job.language}) {out_path}", company=job.company, title=job.title, path=str(out_path))
        return

    logger.info("Running %d draft(s) across %d worker(s)", len(shortlisted_jobs), workers)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        fut_to_job = {
            ex.submit(generate_motivation_letter, job, _cv_for(job.language), config): job
            for job in shortlisted_jobs
        }
        for fut in as_completed(fut_to_job):
            job = fut_to_job[fut]
            try:
                _, out_path = fut.result()
            except Exception as exc:
                logger.error("Failed to draft %s — %s: %s", job.company, job.title, exc)
                continue
            storage.update_letter(job.url, str(out_path), status=JobStatus.DRAFTED.value)
            stats.drafted += 1
            log_event(logger, 20, f"Drafted ({job.language}) {out_path}", company=job.company, title=job.title, path=str(out_path))


class ApplicationService:
    """Reusable facade called by both the CLI and the future Dashboard."""

    def __init__(self, config: SearchConfig, storage: JobStorage) -> None:
        self.config = config
        self.storage = storage

    def draft_letters(self) -> RunStats:
        stats = RunStats()
        with self.storage.session():
            run_letter_generation(self.config, self.storage, stats)
        return stats
