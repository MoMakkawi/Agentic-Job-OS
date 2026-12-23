"""Template Method base class for all direct company career-site scrapers."""

from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Callable, ClassVar, Iterator, Optional
from urllib.parse import urlparse

from scrapling.fetchers import FetcherSession

from core.concurrency import (
    AdaptiveConcurrencyController,
    compute_concurrency_plan,
)
from core.dedup import canonicalize_url, compute_content_hash, detect_language
from core.extractor import extract_offer_metadata
from core.filters import (
    filter_detailed_offer,
    filter_listing_candidate,
    filters_from_config,
)
from core.geo import infer_contract_from_text
from core.models import JobOffer, JobStatus, SearchConfig
from scrapers.base import (
    DEFAULT_BROWSER_HEADERS,
    DEFAULT_JSON_HEADERS,
    HumanInterventionRequiredError,
    NetworkOfflineError,
    ScraplingHttpClient,
    ScrapingCancelledError,
    run_parallel_detail_fetch,
)
from scrapers.companies.models import (
    CompanyMeta,
    CompanyRunResult,
    RawJobDetail,
    RawListing,
)


def _normalize_host(url: str) -> str:
    host = (urlparse(url or "").hostname or "").strip().lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def _preserve_specific_location(cleaned_loc: str, filtered_loc: str) -> str:
    """Keep a cleaned city string when generic France validation collapses it to 'France'."""
    cleaned = (cleaned_loc or "").strip()
    filtered = (filtered_loc or "").strip()
    if not filtered:
        return cleaned
    if filtered.lower() == "france" and cleaned and cleaned.lower() != "france":
        return cleaned
    return filtered


class BaseCompanyScraper(ABC):
    """Owns the shared company scraping pipeline; subclasses only implement site specifics."""

    meta: ClassVar[CompanyMeta]

    def _default_headers(self) -> dict[str, str]:
        return (
            DEFAULT_JSON_HEADERS
            if self.meta.request_headers == "json"
            else DEFAULT_BROWSER_HEADERS
        )

    def _create_http_client(
        self,
        config: SearchConfig,
        *,
        log_fn: Callable[[str], None],
        stop_event: Optional[threading.Event] = None,
    ) -> ScraplingHttpClient:
        timeout_sec = max(12.0, config.scraper.timeout_ms / 1000.0)
        return ScraplingHttpClient(
            session_factory=FetcherSession,
            headers=self._default_headers(),
            timeout_sec=timeout_sec,
            min_delay_sec=config.scraper.min_delay_sec,
            max_delay_sec=config.scraper.max_delay_sec,
            log_fn=log_fn,
            source_label=f"company:{self.meta.slug}",
            stop_event=stop_event,
            rate_limiter=config.scraper.rate_limiter,
            rate_limit_profile=self.meta.detail_profile,
            network_guard=config.scraper.network_guard,
        )

    # ------------------------------------------------------------------
    # Hooks implemented / overridden by protocol adapters & site classes
    # ------------------------------------------------------------------

    @abstractmethod
    def iter_listings(
        self,
        client: ScraplingHttpClient,
        config: SearchConfig,
        *,
        max_pages: int = 0,
        keyword_override: Optional[str] = None,
        location_override: Optional[str] = None,
        stop_event: Optional[threading.Event] = None,
        log_fn: Optional[Callable[[str], None]] = None,
    ) -> Iterator[RawListing]:
        """Yield raw job listing summaries from the company's careers site."""

    def fetch_detail(
        self,
        client: ScraplingHttpClient,
        listing: RawListing,
        config: SearchConfig,
    ) -> Optional[RawJobDetail]:
        """Fetch full details for a single listing. Override when a detail request is needed."""
        return None

    def normalize_location(
        self,
        raw_location: str,
        all_locations: tuple[str, ...] = (),
    ) -> str:
        """Normalize company-specific location formatting into clean display text."""
        return (raw_location or "").strip()

    def normalize_contract(
        self,
        listing: RawListing,
        detail: Optional[RawJobDetail],
    ) -> str:
        """Resolve contract type from detail payload, listing metadata, or title."""
        raw = ((detail.contract_type if detail else "") or listing.contract_type or "").strip()
        return raw or infer_contract_from_text(listing.title)

    def detect_easy_apply(
        self,
        listing: RawListing,
        detail: Optional[RawJobDetail],
        extracted_easy_apply: str,
    ) -> str:
        """Mark external ATS redirects as 'No'; otherwise default direct company apply to 'Yes'."""
        apply_url = ((detail.apply_url if detail else "") or listing.apply_url or "").strip()
        if apply_url:
            apply_host = _normalize_host(apply_url)
            site_hosts = {
                h
                for h in (
                    _normalize_host(self.meta.base_url),
                    _normalize_host(self.meta.careers_url),
                )
                if h
            }
            if apply_host and site_hosts and apply_host not in site_hosts:
                return "No"
        return extracted_easy_apply or "Yes"

    def build_job_id(self, listing: RawListing) -> str:
        """Build a stable source-scoped job identifier."""
        return f"{self.meta.slug}-{listing.external_id}" if listing.external_id else ""

    # ------------------------------------------------------------------
    # Shared pipeline template (Stage A listing -> filter -> Stage B detail)
    # ------------------------------------------------------------------

    def _build_offer(
        self,
        listing: RawListing,
        cleaned_location: str,
        detail: Optional[RawJobDetail],
        config: SearchConfig,
        *,
        enforce_detail_filters: bool = True,
        filters: Optional[Any] = None,
    ) -> Optional[JobOffer]:
        clean_url = canonicalize_url(listing.url)
        if not clean_url:
            return None

        description = (
            (detail.description if detail and detail.description else "")
            or listing.description
            or ""
        ).strip()
        html = (detail.html if detail else "") or ""
        posted_date = (
            (detail.posted_date if detail and detail.posted_date else "")
            or listing.posted_date
            or ""
        ).strip()
        location = cleaned_location
        if not location and detail and detail.location:
            location = self.normalize_location(detail.location, listing.all_locations)

        source_tag = f"company:{self.meta.slug}"
        language = detect_language(description or listing.title, default="en")
        contract_type = self.normalize_contract(listing, detail)

        extracted = extract_offer_metadata(
            description=description,
            title=listing.title,
            html=html,
            source=source_tag,
        )
        easy_apply = self.detect_easy_apply(listing, detail, extracted["easy_apply"])

        if enforce_detail_filters:
            active_filters = filters if filters is not None else filters_from_config(config)
            decision = filter_detailed_offer(
                title=listing.title,
                location=location,
                contract_type=contract_type,
                company=self.meta.name,
                posted_date=posted_date,
                description=description,
                language=language,
                easy_apply=easy_apply,
                years_required=extracted["years_required"],
                filters=active_filters,
                check_keywords=False,
                check_location=False,
            )
            if not decision.keep:
                return None

        fetched_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        return JobOffer(
            job_id=self.build_job_id(listing),
            source=source_tag,
            title=listing.title.strip(),
            company=self.meta.name.strip(),
            location=location.strip(),
            contract_type=contract_type,
            posted_date=posted_date,
            url=clean_url,
            description=description,
            language=language,
            fetched_at=fetched_at,
            content_hash=compute_content_hash(description) if description else "",
            status=JobStatus.NEW.value,
            easy_apply=easy_apply,
            years_required=extracted["years_required"],
            required_languages=extracted["required_languages"],
            language_levels=extracted["language_levels"],
        )

    def scrape_company(
        self,
        config: SearchConfig,
        *,
        max_pages: Optional[int] = None,
        max_jobs: Optional[int] = None,
        keyword_override: Optional[str] = None,
        location_override: Optional[str] = None,
        listing_only: bool = False,
        known_described_urls: Optional[set[str]] = None,
        cached_skip_urls: Optional[set[str]] = None,
        on_offer: Optional[Callable[[JobOffer], None]] = None,
        on_url_outcome: Optional[Callable[[str, str, str], None]] = None,
        stop_event: Optional[threading.Event] = None,
        log_fn: Optional[Callable[[str], None]] = None,
    ) -> tuple[list[JobOffer], CompanyRunResult]:
        """Execute Stage A (listings + pre-filter) and Stage B (details + enrich + post-filter)."""
        t0 = time.perf_counter()
        log = log_fn or (lambda msg: print(msg))
        label = f"company:{self.meta.slug}"
        result = CompanyRunResult(
            slug=self.meta.slug,
            company=self.meta.name,
            adapter=self.meta.adapter,
        )

        raw_pages = config.scraper.max_pages if max_pages is None else max_pages
        pages_limit = raw_pages if (raw_pages and raw_pages > 0) else 0
        raw_jobs = config.scraper.max_jobs_per_run if max_jobs is None else max_jobs
        jobs_limit = raw_jobs if (raw_jobs and raw_jobs > 0) else 0
        filters = filters_from_config(config)
        known_urls = {canonicalize_url(u) for u in (known_described_urls or set()) if u}
        if cached_skip_urls:
            known_urls.update(canonicalize_url(u) for u in cached_skip_urls if u)

        collected: list[JobOffer] = []
        candidates: list[tuple[RawListing, str]] = []
        seen_urls: set[str] = set()

        def _stopped() -> bool:
            return bool(stop_event is not None and stop_event.is_set())

        def _finalize(status: str, error: str = "") -> tuple[list[JobOffer], CompanyRunResult]:
            result.collected = len(collected)
            result.elapsed_sec = round(time.perf_counter() - t0, 2)
            result.status = status
            result.error = error
            return collected, result

        # Stage A: Iterate listings and apply shared pre-filters
        try:
            with self._create_http_client(config, log_fn=log, stop_event=stop_event) as client:
                for listing in self.iter_listings(
                    client,
                    config,
                    max_pages=pages_limit,
                    keyword_override=keyword_override,
                    location_override=location_override,
                    stop_event=stop_event,
                    log_fn=log,
                ):
                    if _stopped():
                        return _finalize("stopped")
                    result.scanned += 1
                    clean_url = canonicalize_url(listing.url)
                    if not clean_url or clean_url in seen_urls:
                        continue
                    seen_urls.add(clean_url)

                    cleaned_loc = self.normalize_location(
                        listing.location, listing.all_locations
                    )
                    extra_loc = " ".join(listing.all_locations)
                    decision = filter_listing_candidate(
                        title=listing.title,
                        location=cleaned_loc,
                        contract_type=self.normalize_contract(listing, None),
                        company=self.meta.name,
                        posted_date=listing.posted_date,
                        extra_location_text=extra_loc,
                        filters=filters,
                        keyword_override=keyword_override,
                    )
                    if not decision.keep:
                        continue

                    result.matched_listings += 1
                    final_loc = _preserve_specific_location(cleaned_loc, decision.location)

                    if not listing_only and clean_url in known_urls:
                        result.skipped_known += 1
                        continue

                    candidates.append((listing, final_loc))
                    if listing_only and jobs_limit and len(candidates) >= jobs_limit:
                        break
        except ScrapingCancelledError:
            return _finalize("stopped")
        except NetworkOfflineError as exc:
            exc.partial_offers = collected
            result.collected = len(collected)
            result.elapsed_sec = round(time.perf_counter() - t0, 2)
            result.status = "offline"
            result.error = exc.reason
            raise
        except HumanInterventionRequiredError as exc:
            exc.partial_offers = collected
            result.collected = len(collected)
            result.elapsed_sec = round(time.perf_counter() - t0, 2)
            result.status = "blocked"
            result.error = exc.reason
            raise

        if _stopped():
            return _finalize("stopped")

        if not candidates:
            return _finalize("ok")

        # Listing-only mode skips detail requests
        if listing_only:
            for listing, final_loc in candidates:
                if jobs_limit and len(collected) >= jobs_limit:
                    break
                offer = self._build_offer(
                    listing,
                    final_loc,
                    None,
                    config,
                    enforce_detail_filters=False,
                    filters=filters,
                )
                if offer is not None:
                    collected.append(offer)
                    if on_offer is not None:
                        on_offer(offer)
            return _finalize("ok")

        # Stage B: Build directly if listing already carries full description; otherwise fetch details
        direct_candidates: list[tuple[RawListing, str]] = []
        detail_candidates: list[tuple[RawListing, str]] = []
        for pair in candidates:
            if len((pair[0].description or "").strip()) >= 40:
                direct_candidates.append(pair)
            else:
                detail_candidates.append(pair)

        for listing, final_loc in direct_candidates:
            if _stopped() or (jobs_limit and len(collected) >= jobs_limit):
                break
            offer = self._build_offer(
                listing,
                final_loc,
                None,
                config,
                enforce_detail_filters=True,
                filters=filters,
            )
            if offer is not None:
                collected.append(offer)
                if on_offer is not None:
                    on_offer(offer)
            else:
                result.filtered_after_detail += 1

        remaining_limit = (jobs_limit - len(collected)) if jobs_limit else 0
        if detail_candidates and (not jobs_limit or remaining_limit > 0) and not _stopped():
            filter_lock = threading.Lock()
            detail_plan = compute_concurrency_plan(
                config.scraper.concurrency,
                source_profile=self.meta.detail_profile,
                min_delay_sec=config.scraper.min_delay_sec,
                max_delay_sec=config.scraper.max_delay_sec,
                active_sources=config.scraper.active_sources_count,
                item_count=len(detail_candidates),
                jobs_limit=remaining_limit,
            )
            controller = (
                AdaptiveConcurrencyController(detail_plan, log_fn=log, source_label=label)
                if detail_plan.mode == "auto"
                else None
            )

            def _process_one(
                client: ScraplingHttpClient,
                idx: int,
                total: int,
                pair: tuple[RawListing, str],
            ) -> Optional[JobOffer]:
                listing, final_loc = pair
                detail = self.fetch_detail(client, listing, config)
                offer = self._build_offer(
                    listing,
                    final_loc,
                    detail,
                    config,
                    enforce_detail_filters=True,
                    filters=filters,
                )
                if offer is None:
                    with filter_lock:
                        result.filtered_after_detail += 1
                    if on_url_outcome is not None:
                        on_url_outcome(canonicalize_url(listing.url), "FILTERED", "detail filter mismatch")
                return offer

            try:
                fetched_offers = run_parallel_detail_fetch(
                    detail_candidates,
                    concurrency=detail_plan.max_workers,
                    jobs_limit=remaining_limit,
                    client_factory=lambda: self._create_http_client(
                        config, log_fn=log, stop_event=stop_event
                    ),
                    process_item=_process_one,
                    on_offer=on_offer,
                    log_fn=log,
                    source_label=label,
                    stop_event=stop_event,
                    controller=controller,
                )
                collected.extend(fetched_offers)
            except NetworkOfflineError as exc:
                combined = collected + list(exc.partial_offers or [])
                exc.partial_offers = combined
                result.collected = len(combined)
                result.elapsed_sec = round(time.perf_counter() - t0, 2)
                result.status = "offline"
                result.error = exc.reason
                raise
            except HumanInterventionRequiredError as exc:
                combined = collected + list(exc.partial_offers or [])
                exc.partial_offers = combined
                result.collected = len(combined)
                result.elapsed_sec = round(time.perf_counter() - t0, 2)
                result.status = "blocked"
                result.error = exc.reason
                raise

        if result.skipped_known:
            log(f"[{label}] Skipped {result.skipped_known} already-described offer(s).")
        return _finalize("stopped" if _stopped() else "ok")
