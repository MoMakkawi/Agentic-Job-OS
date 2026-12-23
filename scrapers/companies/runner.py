"""Orchestrator runner for Part 2: Direct Company Career Sites (`--source companies`)."""

from __future__ import annotations

import threading
import time
from typing import Optional, Type

from core.models import CompanyOverrideConfig, JobOffer, SearchConfig
from scrapers.base import (
    BaseScraper,
    HumanInterventionRequiredError,
    NetworkOfflineError,
    ScrapingCancelledError,
    run_parallel_work,
)
from scrapers.companies.base import BaseCompanyScraper
from scrapers.companies.models import CompanyRunResult
from scrapers.companies.registry import discover_companies


def format_company_health_table(results: list[CompanyRunResult]) -> str:
    """Format a compact, readable per-company health table for run logs."""
    if not results:
        return ""
    header = (
        f"{'Company':<16} | {'Adapter':<10} | {'Scanned':>7} | {'Matched':>7} | "
        f"{'Skipped':>7} | {'Kept':>4} | {'Time':>6} | Status"
    )
    sep = (
        f"{'-' * 16}-+-{'-' * 10}-+-{'-' * 7}-+-{'-' * 7}-+-"
        f"{'-' * 7}-+-{'-' * 4}-+-{'-' * 6}-+-{'-' * 16}"
    )
    lines = ["[companies] Health Summary:", header, sep]
    for r in results:
        if r.status == "ok" and r.scanned == 0:
            status_text = "WARN (0 scanned)"
        elif r.status == "error" and r.error:
            status_text = f"error: {r.error[:40]}"
        elif r.status == "blocked" and r.error:
            status_text = f"blocked: {r.error[:38]}"
        else:
            status_text = r.status
        lines.append(
            f"{r.company[:16]:<16} | {r.adapter[:10]:<10} | {r.scanned:>7} | "
            f"{r.matched_listings:>7} | {r.skipped_known:>7} | {r.collected:>4} | "
            f"{r.elapsed_sec:>5.1f}s | {status_text}"
        )
    return "\n".join(lines)


class CompanySitesScraper(BaseScraper):
    """Runs all enabled (or `--company`-selected) direct company scrapers."""

    source_name = "companies"

    def __init__(self, logger=None) -> None:
        super().__init__(logger=logger)
        self.last_results: list[CompanyRunResult] = []

    def _select_sites(
        self, config: SearchConfig
    ) -> list[tuple[Type[BaseCompanyScraper], Optional[CompanyOverrideConfig]]]:
        discovered = discover_companies()
        overrides = config.company_overrides or {}
        requested = [s.strip().lower() for s in (config.company_filter or []) if s.strip()]

        if requested:
            selected: list[tuple[Type[BaseCompanyScraper], Optional[CompanyOverrideConfig]]] = []
            seen: set[str] = set()
            for slug in requested:
                if slug in seen:
                    continue
                seen.add(slug)
                cls = discovered.get(slug)
                if cls is None:
                    self._info(
                        f"[companies] Unknown company slug '{slug}' (available: "
                        f"{', '.join(sorted(discovered)) or 'none'}), skipping."
                    )
                    continue
                selected.append((cls, overrides.get(slug)))
            return selected

        active: list[tuple[Type[BaseCompanyScraper], Optional[CompanyOverrideConfig]]] = []
        for slug in sorted(discovered):
            ov = overrides.get(slug)
            if ov is not None and not ov.enabled:
                continue
            active.append((discovered[slug], ov))
        return active

    def scrape(
        self,
        config: SearchConfig,
        max_pages: Optional[int] = None,
        max_jobs: Optional[int] = None,
        keyword_override: Optional[str] = None,
        listing_only: Optional[bool] = None,
    ) -> list[JobOffer]:
        self.last_results = []
        targets = self._select_sites(config)
        if not targets:
            self._info("[companies] No matching enabled company scrapers found.")
            return []

        checkpoint = self._checkpoint
        if checkpoint is not None:
            done_units = checkpoint.get_completed_units(self.source_name)
            before = len(targets)
            targets = [t for t in targets if f"company:{t[0].meta.slug}" not in done_units]
            skipped = before - len(targets)
            if skipped > 0:
                self._info(
                    f"[companies] Resuming from checkpoint — skipping {skipped} completed company site(s)."
                )
        if not targets:
            return []

        raw_jobs = config.scraper.max_jobs_per_run if max_jobs is None else max_jobs
        jobs_limit = raw_jobs if (raw_jobs and raw_jobs > 0) else 0
        known_snapshot = set(self._known_described_urls)
        cached_snapshot = set(self._cached_skip_urls)

        def _worker(
            idx: int,
            total: int,
            target: tuple[Type[BaseCompanyScraper], Optional[CompanyOverrideConfig]],
            combined_stop: threading.Event,
        ) -> tuple[CompanyRunResult, list[JobOffer]]:
            cls, ov = target
            scraper = cls()
            meta = scraper.meta

            eff_pages = max_pages if max_pages is not None else (ov.max_pages if ov else None)
            eff_jobs = max_jobs if max_jobs is not None else (ov.max_jobs if ov else None)
            eff_location = ov.location if (ov and ov.location is not None) else None
            eff_listing_only = (
                bool(listing_only)
                if listing_only is not None
                else (bool(ov.listing_only) if (ov and ov.listing_only is not None) else False)
            )

            t0 = time.perf_counter()
            try:
                offers, res = scraper.scrape_company(
                    config,
                    max_pages=eff_pages,
                    max_jobs=eff_jobs,
                    keyword_override=keyword_override,
                    location_override=eff_location,
                    listing_only=eff_listing_only,
                    known_described_urls=known_snapshot,
                    cached_skip_urls=cached_snapshot,
                    on_offer=self._on_offer,
                    on_url_outcome=self._record_outcome,
                    stop_event=combined_stop,
                    log_fn=self._info,
                )
                return res, offers
            except ScrapingCancelledError:
                return (
                    CompanyRunResult(
                        slug=meta.slug,
                        company=meta.name,
                        adapter=meta.adapter,
                        elapsed_sec=round(time.perf_counter() - t0, 2),
                        status="stopped",
                    ),
                    [],
                )
            except (HumanInterventionRequiredError, NetworkOfflineError):
                raise
            except Exception as exc:
                self._info(
                    f"[companies] ({idx}/{total}) {meta.name} ({meta.adapter}) skipped: {exc}"
                )
                return (
                    CompanyRunResult(
                        slug=meta.slug,
                        company=meta.name,
                        adapter=meta.adapter,
                        elapsed_sec=round(time.perf_counter() - t0, 2),
                        status="error",
                        error=str(exc),
                    ),
                    [],
                )

        def _on_result(res: CompanyRunResult, _offers: list[JobOffer]) -> None:
            if checkpoint is not None and res.status == "ok":
                checkpoint.mark_unit_done(self.source_name, f"company:{res.slug}")
            self._info(
                f"[companies] {res.company:<14} ({res.adapter:<9}) -> "
                f"scanned={res.scanned}, matched={res.matched_listings}, "
                f"kept={res.collected} ({res.elapsed_sec:.1f}s, {res.status})"
            )

        results, collected = run_parallel_work(
            targets,
            worker_fn=_worker,
            concurrency=config.scraper.concurrency,
            source_profile="multi_host_api",
            active_sources=config.scraper.active_sources_count,
            jobs_limit=jobs_limit,
            log_fn=self._info,
            source_label="companies",
            stop_event=self._stop_event,
            on_result=_on_result,
            is_success=lambda res: res.status != "error",
        )

        self.last_results = list(results)
        table = format_company_health_table(self.last_results)
        if table:
            self._info(table)
        self._info(f"[companies] Total collected: {len(collected)} direct company offer(s).")
        return collected
