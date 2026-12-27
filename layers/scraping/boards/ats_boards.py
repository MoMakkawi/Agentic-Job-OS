"""Public company ATS JSON API scraper (Greenhouse, Ashby, Lever, SmartRecruiters).

Provides full job descriptions, apply type, required years of experience, and required
languages/levels directly from official public employer career board APIs with zero
API keys and zero anti-bot bypassing.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from scrapling.fetchers import (
    Fetcher,
    Fetcher as _REAL_FETCHER,
    FetcherSession,
)

from layers.scraping.utils.concurrency import (
    AdaptiveConcurrencyController,
    compute_concurrency_plan,
)
from layers.scraping.utils.dedup import canonicalize_url, compute_content_hash, detect_language
from layers.scraping.utils.extractor import extract_offer_metadata
from layers.cleaning.filters import (
    JobFilters,
    filter_detailed_offer,
    filter_listing_candidate,
    filters_from_config,
)
from layers.scraping.utils.geo import infer_contract_from_text
from shared.models import ATSBoardConfig, JobOffer, JobStatus, SearchConfig
from layers.scraping.base import (
    BaseScraper,
    DEFAULT_JSON_HEADERS,
    HumanInterventionRequiredError,
    NetworkOfflineError,
    ScrapingCancelledError,
    _interruptible_delay,
    html_to_clean_text,
    normalize_iso_date,
)

_LEVER_CONTRACT_MAP = {
    "full-time": "CDI",
    "permanent": "CDI",
    "fixed-term": "CDD",
    "contract": "CDD",
    "internship": "Stage",
    "intern": "Stage",
    "apprenticeship": "Alternance",
    "freelance": "Freelance",
}

_SR_CONTRACT_MAP = {
    "full-time": "CDI",
    "permanent": "CDI",
    "temporary": "CDD",
    "fixed term": "CDD",
    "intern": "Stage",
    "internship": "Stage",
    "apprenticeship": "Alternance",
    "freelance": "Freelance",
}


def _html_to_text(raw: str) -> str:
    return html_to_clean_text(raw, unescape=True)


def _matches_filters(
    title: str,
    location: str,
    contract_type: str,
    config: SearchConfig,
    keyword_override: Optional[str] = None,
    extra_location_text: str = "",
    company: str = "",
    posted_date: str = "",
    filters: Optional[JobFilters] = None,
) -> tuple[bool, str]:
    """Apply shared JobFilters to an ATS listing summary."""
    active_filters = filters if filters is not None else filters_from_config(config)
    decision = filter_listing_candidate(
        title=title,
        location=location,
        contract_type=contract_type,
        company=company,
        posted_date=posted_date,
        extra_location_text=extra_location_text,
        filters=active_filters,
        keyword_override=keyword_override,
    )
    return decision.keep, decision.location


def _build_offer(
    *,
    job_id: str,
    provider: str,
    title: str,
    company: str,
    location: str,
    contract_type: str,
    posted_date: str,
    url: str,
    description: str,
    config: SearchConfig,
    filters: Optional[JobFilters] = None,
) -> Optional[JobOffer]:
    desc = (description or "").strip()
    lang = detect_language(desc or title, default="en")
    final_contract = contract_type or infer_contract_from_text(title)

    extracted = extract_offer_metadata(
        description=desc,
        title=title,
        html="",
        source=f"ats:{provider}",
    )
    # Direct public company career boards support direct on-site application without third-party redirects.
    easy_apply = extracted["easy_apply"] or "Yes"

    active_filters = filters if filters is not None else filters_from_config(config)
    detail_decision = filter_detailed_offer(
        title=title,
        location=location,
        contract_type=final_contract,
        company=company,
        posted_date=posted_date,
        description=desc,
        language=lang,
        easy_apply=easy_apply,
        years_required=extracted["years_required"],
        filters=active_filters,
        check_keywords=False,
        check_location=False,
    )
    if not detail_decision.keep:
        return None

    fetched_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    return JobOffer(
        job_id=job_id,
        source=f"ats:{provider}",
        title=title.strip(),
        company=company.strip(),
        location=location.strip(),
        contract_type=final_contract,
        posted_date=posted_date,
        url=canonicalize_url(url),
        description=desc,
        language=lang,
        fetched_at=fetched_at,
        content_hash=compute_content_hash(desc) if desc else "",
        status=JobStatus.NEW.value,
        easy_apply=easy_apply,
        years_required=extracted["years_required"],
        required_languages=extracted["required_languages"],
        language_levels=extracted["language_levels"],
    )


def parse_greenhouse_jobs(
    payload: dict[str, Any],
    company: str,
    config: SearchConfig,
    keyword_override: Optional[str] = None,
    skip_url_fn: Optional[Callable[[str], bool]] = None,
) -> list[JobOffer]:
    filters = filters_from_config(config)
    offers: list[JobOffer] = []
    for item in payload.get("jobs") or []:
        url = str(item.get("absolute_url") or "")
        if not url:
            continue
        if skip_url_fn is not None and skip_url_fn(url):
            continue
        title = str(item.get("title") or "").strip()
        loc_obj = item.get("location") or {}
        location = str(loc_obj.get("name") or "").strip() if isinstance(loc_obj, dict) else str(loc_obj)
        offices = item.get("offices") or []
        office_locs = " ".join(
            str(o.get("location") or o.get("name") or "") for o in offices if isinstance(o, dict)
        )

        posted_date = normalize_iso_date(item.get("updated_at") or item.get("first_published"))
        keep, final_loc = _matches_filters(
            title=title,
            location=location,
            contract_type="",
            config=config,
            keyword_override=keyword_override,
            extra_location_text=office_locs,
            company=company,
            posted_date=posted_date,
            filters=filters,
        )
        if not keep:
            continue

        desc = _html_to_text(str(item.get("content") or ""))
        job_id = str(item.get("id") or "")
        offer = _build_offer(
            job_id=f"gh-{job_id}" if job_id else "",
            provider="greenhouse",
            title=title,
            company=company,
            location=final_loc,
            contract_type=infer_contract_from_text(title),
            posted_date=posted_date,
            url=url,
            description=desc,
            config=config,
            filters=filters,
        )
        if offer is not None:
            offers.append(offer)
    return offers


def parse_ashby_jobs(
    payload: dict[str, Any],
    company: str,
    config: SearchConfig,
    keyword_override: Optional[str] = None,
    skip_url_fn: Optional[Callable[[str], bool]] = None,
) -> list[JobOffer]:
    filters = filters_from_config(config)
    offers: list[JobOffer] = []
    for item in payload.get("jobs") or []:
        url = str(item.get("jobUrl") or item.get("applyUrl") or "")
        if not url:
            continue
        if skip_url_fn is not None and skip_url_fn(url):
            continue
        title = str(item.get("title") or "").strip()
        primary_loc = str(item.get("location") or "").strip()
        secondary = item.get("secondaryLocations") or []
        sec_locs = [
            str(s.get("location") or "") for s in secondary if isinstance(s, dict) and s.get("location")
        ]
        posted_date = normalize_iso_date(item.get("publishedAt"))
        # Prefer primary location; also accept French secondary locations.
        matched_loc = ""
        keep = False
        for candidate_loc in [primary_loc, *sec_locs]:
            if not candidate_loc:
                continue
            ok, fr_loc = _matches_filters(
                title=title,
                location=candidate_loc,
                contract_type=_map_ashby_contract(str(item.get("employmentType") or "")),
                config=config,
                keyword_override=keyword_override,
                company=company,
                posted_date=posted_date,
                filters=filters,
            )
            if ok:
                keep = True
                matched_loc = fr_loc
                break
        if not keep:
            continue

        desc = str(item.get("descriptionPlain") or "").strip()
        if not desc and item.get("descriptionHtml"):
            desc = _html_to_text(str(item["descriptionHtml"]))
        job_id = str(item.get("id") or "")
        offer = _build_offer(
            job_id=f"ashby-{job_id}" if job_id else "",
            provider="ashby",
            title=title,
            company=company,
            location=matched_loc,
            contract_type=_map_ashby_contract(str(item.get("employmentType") or "")) or infer_contract_from_text(title),
            posted_date=posted_date,
            url=url,
            description=desc,
            config=config,
            filters=filters,
        )
        if offer is not None:
            offers.append(offer)
    return offers


def _map_ashby_contract(emp: str) -> str:
    low = (emp or "").strip().lower()
    if low == "fulltime":
        return "CDI"
    if low == "contract":
        return "CDD"
    if low == "intern":
        return "Stage"
    if low == "parttime":
        return ""
    return ""


def parse_lever_jobs(
    payload: Any,
    company: str,
    config: SearchConfig,
    keyword_override: Optional[str] = None,
    skip_url_fn: Optional[Callable[[str], bool]] = None,
) -> list[JobOffer]:
    filters = filters_from_config(config)
    items = payload if isinstance(payload, list) else []
    offers: list[JobOffer] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = str(item.get("hostedUrl") or item.get("applyUrl") or "")
        if not url:
            continue
        if skip_url_fn is not None and skip_url_fn(url):
            continue
        title = str(item.get("text") or "").strip()
        cats = item.get("categories") or {}
        location = str(cats.get("location") or "").strip()
        all_locs = " ".join(str(x) for x in (cats.get("allLocations") or []) if x)
        country = str(item.get("country") or "").strip()
        raw_comm = str(cats.get("commitment") or "").strip().lower()
        contract_type = ""
        for k, v in _LEVER_CONTRACT_MAP.items():
            if k in raw_comm:
                contract_type = v
                break

        extra_loc = all_locs
        if country.upper() == "FR" and not location:
            extra_loc = f"{extra_loc} France".strip()

        posted_date = normalize_iso_date(item.get("createdAt"))
        keep, final_loc = _matches_filters(
            title=title,
            location=location,
            contract_type=contract_type,
            config=config,
            keyword_override=keyword_override,
            extra_location_text=extra_loc,
            company=company,
            posted_date=posted_date,
            filters=filters,
        )
        if not keep:
            continue

        desc_parts: list[str] = []
        if item.get("descriptionPlain"):
            desc_parts.append(str(item["descriptionPlain"]).strip())
        elif item.get("description"):
            desc_parts.append(_html_to_text(str(item["description"])))
        for lst in item.get("lists") or []:
            if isinstance(lst, dict):
                heading = str(lst.get("text") or "").strip()
                content = _html_to_text(str(lst.get("content") or ""))
                if heading or content:
                    desc_parts.append(f"{heading}\n{content}".strip())
        if item.get("additionalPlain"):
            desc_parts.append(str(item["additionalPlain"]).strip())

        desc = "\n\n".join(p for p in desc_parts if p).strip()
        job_id = str(item.get("id") or "")
        offer = _build_offer(
            job_id=f"lever-{job_id}" if job_id else "",
            provider="lever",
            title=title,
            company=company,
            location=final_loc,
            contract_type=contract_type or infer_contract_from_text(title),
            posted_date=posted_date,
            url=url,
            description=desc,
            config=config,
            filters=filters,
        )
        if offer is not None:
            offers.append(offer)
    return offers


def parse_smartrecruiters_list(
    payload: dict[str, Any],
    company: str,
    slug: str,
    config: SearchConfig,
    keyword_override: Optional[str] = None,
) -> list[dict[str, str]]:
    """Filter SmartRecruiters posting summaries before fetching full detail descriptions."""
    filters = filters_from_config(config)
    candidates: list[dict[str, str]] = []
    for item in payload.get("content") or []:
        title = str(item.get("name") or "").strip()
        loc_obj = item.get("location") or {}
        city = str(loc_obj.get("city") or "").strip()
        country = str(loc_obj.get("country") or "").strip().lower()
        location = f"{city}, France" if (city and country == "fr") else (city or ("France" if country == "fr" else country))
        emp_obj = item.get("typeOfEmployment") or {}
        raw_emp = str(emp_obj.get("label") or emp_obj.get("id") or "").strip().lower()
        contract_type = ""
        for k, v in _SR_CONTRACT_MAP.items():
            if k in raw_emp:
                contract_type = v
                break

        posted_date = normalize_iso_date(item.get("releasedDate"))
        keep, final_loc = _matches_filters(
            title=title,
            location=location,
            contract_type=contract_type,
            config=config,
            keyword_override=keyword_override,
            company=company,
            posted_date=posted_date,
            filters=filters,
        )
        if not keep:
            continue

        posting_id = str(item.get("id") or "").strip()
        if not posting_id:
            continue
        candidates.append(
            {
                "id": posting_id,
                "slug": slug,
                "company": company,
                "title": title,
                "location": final_loc,
                "contract_type": contract_type,
                "posted_date": posted_date,
                "url": f"https://jobs.smartrecruiters.com/{slug}/{posting_id}",
            }
        )
    return candidates


def extract_smartrecruiters_description(detail_payload: dict[str, Any]) -> str:
    job_ad = detail_payload.get("jobAd") or {}
    sections = job_ad.get("sections") or {}
    parts: list[str] = []
    for key in ("companyDescription", "jobDescription", "qualifications", "additionalInformation"):
        sec = sections.get(key)
        if isinstance(sec, dict) and sec.get("text"):
            title = str(sec.get("title") or "").strip()
            body = _html_to_text(str(sec["text"]))
            if body:
                parts.append(f"{title}\n{body}".strip() if title else body)
    return "\n\n".join(parts).strip()


class ATSBoardsScraper(BaseScraper):
    """Fetches full-description jobs from verified public Greenhouse/Ashby/Lever/SmartRecruiters APIs."""

    source_name = "ats_boards"

    def __init__(self, logger=None) -> None:
        super().__init__(logger=logger)
        self._local = threading.local()
        self._sessions: list[Any] = []
        self._sessions_lock = threading.Lock()
        self._network_guard: Optional[Any] = None

    def _get_session(self, timeout_sec: float) -> Any:
        sess = getattr(self._local, "session", None)
        if sess is not None:
            return sess
        cm = FetcherSession(
            headers=DEFAULT_JSON_HEADERS,
            stealthy_headers=False,
            timeout=timeout_sec,
            retries=1,
        )
        sess = cm.__enter__()
        self._local.session = sess
        with self._sessions_lock:
            self._sessions.append(cm)
        return sess

    def _close_sessions(self) -> None:
        with self._sessions_lock:
            cms = list(self._sessions)
            self._sessions.clear()
        for cm in cms:
            try:
                cm.__exit__(None, None, None)
            except Exception:
                pass
        self._local = threading.local()

    def _fetch_json(self, url: str, timeout_sec: float) -> Any:
        net_guard = self._network_guard
        recovered = 0
        while True:
            if self._is_stopped():
                raise ScrapingCancelledError("Stopped by user")
            if net_guard is not None and not net_guard.wait_if_offline():
                if self._is_stopped():
                    raise ScrapingCancelledError("Stopped by user")
                raise NetworkOfflineError(reason="Internet connection lost", url=url)
            try:
                if Fetcher is _REAL_FETCHER:
                    r = self._get_session(timeout_sec).get(url)
                else:
                    r = Fetcher.get(
                        url,
                        headers=DEFAULT_JSON_HEADERS,
                        stealthy_headers=False,
                        timeout=timeout_sec,
                    )
                break
            except (HumanInterventionRequiredError, ScrapingCancelledError, NetworkOfflineError):
                raise
            except Exception as exc:
                if net_guard is not None:
                    action = net_guard.handle_connection_error(exc, "ats_boards")
                    if action == "offline_timeout":
                        raise NetworkOfflineError(
                            reason="Internet connection lost on ATS API",
                            url=url,
                        ) from exc
                    if action == "recovered" and recovered < 5:
                        recovered += 1
                        continue
                raise
        if r.status == 429:
            raise HumanInterventionRequiredError(
                reason="HTTP 429 rate limit on public ATS API",
                url=url,
            )
        if r.status >= 400:
            raise RuntimeError(f"HTTP {r.status} for {url}")
        return r.json()

    def _fetch_smartrecruiters_seeds(
        self,
        board: ATSBoardConfig,
        config: SearchConfig,
        keyword_override: Optional[str],
        timeout_sec: float,
        stop_event: Optional[threading.Event] = None,
    ) -> list[dict[str, str]]:
        slug = board.slug
        company = board.company or slug
        matched_seeds: list[dict[str, str]] = []
        offset = 0
        limit = 100
        for _ in range(10):
            if self._is_stopped() or (stop_event is not None and stop_event.is_set()):
                return []
            list_url = (
                f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
                f"?country=fr&limit={limit}&offset={offset}"
            )
            data = self._fetch_json(list_url, timeout_sec)
            matched_seeds.extend(
                parse_smartrecruiters_list(
                    data, company, slug, config, keyword_override=keyword_override
                )
            )
            content = data.get("content") or []
            total = int(data.get("totalFound") or 0)
            offset += len(content)
            if not content or offset >= total:
                break

        if self._known_described_urls or self._cached_skip_urls:
            before_count = len(matched_seeds)
            matched_seeds = [s for s in matched_seeds if not self._should_skip_url(s["url"])]
            skipped = before_count - len(matched_seeds)
            if skipped > 0:
                self._info(
                    f"[ats] {company} (smartrecruiters): skipping {skipped} already-saved/cached offer(s)."
                )
        return matched_seeds

    def _fetch_sr_detail(
        self,
        seed: dict[str, str],
        config: SearchConfig,
        filters: JobFilters,
        timeout_sec: float,
        stop_event: Optional[threading.Event] = None,
    ) -> Optional[JobOffer]:
        if self._is_stopped() or (stop_event is not None and stop_event.is_set()):
            return None
        slug = seed["slug"]
        company = seed["company"]
        canon_url = canonicalize_url(seed["url"])
        if self._should_skip_url(canon_url):
            if self._checkpoint is not None:
                self._checkpoint.mark_candidate(self.source_name, canon_url, "SKIPPED")
            return None
        detail_url = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{seed['id']}"
        try:
            detail_data = self._fetch_json(detail_url, timeout_sec)
        except ScrapingCancelledError:
            return None
        except (HumanInterventionRequiredError, NetworkOfflineError):
            if stop_event is not None:
                stop_event.set()
            raise
        except RuntimeError as exc:
            msg = str(exc)
            if "HTTP 404" in msg or "HTTP 410" in msg:
                self._record_outcome(canon_url, "NOT_FOUND", msg)
                if self._checkpoint is not None:
                    self._checkpoint.mark_candidate(self.source_name, canon_url, "SKIPPED")
            return None
        except Exception:
            return None
        desc = extract_smartrecruiters_description(detail_data)
        if not desc:
            self._record_outcome(canon_url, "FILTERED", "empty description")
            if self._checkpoint is not None:
                self._checkpoint.mark_candidate(self.source_name, canon_url, "SKIPPED")
            return None
        apply_url = str(detail_data.get("applyUrl") or seed["url"])
        offer = _build_offer(
            job_id=f"sr-{seed['id']}",
            provider="smartrecruiters",
            title=seed["title"],
            company=company,
            location=seed["location"],
            contract_type=seed["contract_type"],
            posted_date=seed["posted_date"],
            url=str(detail_data.get("postingUrl") or apply_url or seed["url"]),
            description=desc,
            config=config,
            filters=filters,
        )
        if offer is None:
            self._record_outcome(canon_url, "FILTERED", "detail filter mismatch")
            if self._checkpoint is not None:
                self._checkpoint.mark_candidate(self.source_name, canon_url, "SKIPPED")
        elif self._checkpoint is not None:
            self._checkpoint.mark_candidate(self.source_name, canon_url, "DONE")
        return offer

    def _fetch_board(
        self,
        board: ATSBoardConfig,
        config: SearchConfig,
        keyword_override: Optional[str],
        timeout_sec: float,
        stop_event: Optional[threading.Event] = None,
    ) -> list[JobOffer]:
        provider = board.provider.lower()
        slug = board.slug
        company = board.company or slug

        if provider == "greenhouse":
            url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
            return parse_greenhouse_jobs(
                self._fetch_json(url, timeout_sec),
                company,
                config,
                keyword_override=keyword_override,
                skip_url_fn=self._should_skip_url,
            )

        if provider == "ashby":
            url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
            return parse_ashby_jobs(
                self._fetch_json(url, timeout_sec),
                company,
                config,
                keyword_override=keyword_override,
                skip_url_fn=self._should_skip_url,
            )

        if provider == "lever":
            host = "api.eu.lever.co" if board.eu else "api.lever.co"
            url = f"https://{host}/v0/postings/{slug}?mode=json"
            return parse_lever_jobs(
                self._fetch_json(url, timeout_sec),
                company,
                config,
                keyword_override=keyword_override,
                skip_url_fn=self._should_skip_url,
            )

        if provider == "smartrecruiters":
            matched_seeds = self._fetch_smartrecruiters_seeds(
                board, config, keyword_override, timeout_sec, stop_event=stop_event
            )
            if not matched_seeds:
                return []
            filters = filters_from_config(config)
            rate_limiter = config.scraper.rate_limiter
            offers: list[JobOffer] = []
            for idx, seed in enumerate(matched_seeds):
                if self._is_stopped() or (stop_event is not None and stop_event.is_set()):
                    break
                if rate_limiter is not None and self.polite_delay is BaseScraper.polite_delay:
                    rate_limiter.wait_for(
                        seed["url"],
                        profile="single_host_api",
                        min_delay_sec=0.3,
                        max_delay_sec=0.7,
                        stop_event=self._stop_event,
                    )
                elif idx > 0:
                    _interruptible_delay(self.polite_delay, 0.3, 0.7, self._stop_event)
                offer = self._fetch_sr_detail(
                    seed, config, filters, timeout_sec, stop_event=stop_event
                )
                if offer is not None:
                    offers.append(offer)
            return offers

        self._info(f"[ats] Unknown provider '{provider}' for {company}, skipping.")
        return []

    def scrape(
        self,
        config: SearchConfig,
        max_pages: Optional[int] = None,
        max_jobs: Optional[int] = None,
        keyword_override: Optional[str] = None,
    ) -> list[JobOffer]:
        boards = config.ats_boards or []
        if not boards:
            self._info("[ats] No ats_boards configured in config.yaml.")
            return []

        checkpoint = self._checkpoint
        self._network_guard = config.scraper.network_guard
        completed_units = (
            checkpoint.get_completed_units(self.source_name)
            if checkpoint is not None
            else set()
        )
        all_sr_seeds: list[dict[str, str]] = []
        if checkpoint is not None:
            for seed in checkpoint.load_pending_candidates(self.source_name):
                if seed.get("url") and not self._should_skip_url(seed["url"]):
                    all_sr_seeds.append(seed)
            before_boards = len(boards)
            boards = [
                b
                for b in boards
                if f"board:{b.provider.lower()}:{b.slug}" not in completed_units
            ]
            skipped_boards = before_boards - len(boards)
            if skipped_boards > 0:
                self._info(
                    f"[ats] Resuming from checkpoint — skipping {skipped_boards} completed board(s) "
                    f"({len(boards)} remaining, {len(all_sr_seeds)} pending SR detail(s))."
                )

        if not boards and not all_sr_seeds:
            return []

        raw_jobs = config.scraper.max_jobs_per_run if max_jobs is None else max_jobs
        jobs_limit = raw_jobs if (raw_jobs and raw_jobs > 0) else 0
        timeout_sec = max(12.0, config.scraper.timeout_ms / 1000.0)
        board_plan = compute_concurrency_plan(
            config.scraper.concurrency,
            source_profile="multi_host_api",
            min_delay_sec=0.0,
            max_delay_sec=0.0,
            active_sources=config.scraper.active_sources_count,
            item_count=max(1, len(boards)),
            jobs_limit=jobs_limit,
        )
        if board_plan.mode == "auto" and boards:
            self._info(
                f"[auto-threads] ats_boards: start={board_plan.initial_workers}, "
                f"max={board_plan.max_workers} ({board_plan.reason})"
            )
        workers = board_plan.max_workers
        filters = filters_from_config(config)
        rate_limiter = config.scraper.rate_limiter
        collected: list[JobOffer] = []

        def _mark_board_done(board: ATSBoardConfig) -> None:
            if checkpoint is not None:
                checkpoint.mark_unit_done(
                    self.source_name, f"board:{board.provider.lower()}:{board.slug}"
                )

        try:
            if workers <= 1:
                for idx, board in enumerate(boards, start=1):
                    if self._is_stopped() or (jobs_limit and len(collected) >= jobs_limit):
                        break
                    try:
                        if board.provider.lower() == "smartrecruiters":
                            seeds = self._fetch_smartrecruiters_seeds(
                                board, config, keyword_override, timeout_sec
                            )
                            if checkpoint is not None and seeds:
                                checkpoint.save_candidates(
                                    self.source_name,
                                    [(canonicalize_url(s["url"]), s) for s in seeds],
                                )
                            all_sr_seeds.extend(seeds)
                            _mark_board_done(board)
                            if seeds:
                                self._info(
                                    f"[ats] ({idx}/{len(boards)}) {board.company:<16} ({board.provider:<15}) -> {len(seeds)} candidate(s) queued"
                                )
                            continue
                        board_offers = self._fetch_board(board, config, keyword_override, timeout_sec)
                    except ScrapingCancelledError:
                        break
                    except (HumanInterventionRequiredError, NetworkOfflineError) as exc:
                        exc.partial_offers = collected
                        raise
                    except Exception as exc:
                        self._info(f"[ats] ({idx}/{len(boards)}) {board.company} ({board.provider}) skipped: {exc}")
                        continue

                    _mark_board_done(board)
                    if board_offers:
                        self._info(
                            f"[ats] ({idx}/{len(boards)}) {board.company:<16} ({board.provider:<15}) -> {len(board_offers)} match(es) with full description"
                        )
                    for offer in board_offers:
                        if jobs_limit and len(collected) >= jobs_limit:
                            break
                        collected.append(offer)
                        if self._on_offer is not None:
                            self._on_offer(offer)
            else:
                lock = threading.Lock()
                stop_event = threading.Event()
                controller = AdaptiveConcurrencyController(
                    board_plan,
                    log_fn=self._info,
                    source_label="ats",
                    latency_backoff=False,
                )
                board_iter = iter(enumerate(boards, start=1))
                blocker_exc: list[HumanInterventionRequiredError] = []
                offline_exc: list[NetworkOfflineError] = []

                def _board_worker() -> None:
                    while True:
                        if self._is_stopped() or stop_event.is_set():
                            return
                        if not controller.acquire(stop_event=self._stop_event):
                            return
                        with lock:
                            if (
                                self._is_stopped()
                                or stop_event.is_set()
                                or (jobs_limit and len(collected) >= jobs_limit)
                            ):
                                controller.release_cancelled()
                                return
                            nxt = next(board_iter, None)
                        if nxt is None:
                            controller.release_cancelled()
                            return
                        idx, board = nxt
                        t0 = time.perf_counter()
                        try:
                            if board.provider.lower() == "smartrecruiters":
                                seeds = self._fetch_smartrecruiters_seeds(
                                    board,
                                    config,
                                    keyword_override,
                                    timeout_sec,
                                    stop_event=stop_event,
                                )
                                controller.release(time.perf_counter() - t0, success=True)
                                if checkpoint is not None and seeds:
                                    checkpoint.save_candidates(
                                        self.source_name,
                                        [(canonicalize_url(s["url"]), s) for s in seeds],
                                    )
                                _mark_board_done(board)
                                if seeds:
                                    with lock:
                                        all_sr_seeds.extend(seeds)
                                    self._info(
                                        f"[ats] ({idx}/{len(boards)}) {board.company:<16} ({board.provider:<15}) -> {len(seeds)} candidate(s) queued"
                                    )
                                continue
                            board_offers = self._fetch_board(
                                board,
                                config,
                                keyword_override,
                                timeout_sec,
                                stop_event=stop_event,
                            )
                        except ScrapingCancelledError:
                            controller.release_cancelled()
                            return
                        except NetworkOfflineError as exc:
                            controller.release_cancelled()
                            with lock:
                                if not offline_exc:
                                    offline_exc.append(exc)
                                stop_event.set()
                            return
                        except HumanInterventionRequiredError as exc:
                            controller.release_cancelled()
                            with lock:
                                if not blocker_exc:
                                    blocker_exc.append(exc)
                                stop_event.set()
                            return
                        except Exception as exc:
                            controller.release(time.perf_counter() - t0, success=False)
                            self._info(
                                f"[ats] ({idx}/{len(boards)}) {board.company} ({board.provider}) skipped: {exc}"
                            )
                            continue

                        controller.release(time.perf_counter() - t0, success=True)
                        _mark_board_done(board)
                        if board_offers:
                            self._info(
                                f"[ats] ({idx}/{len(boards)}) {board.company:<16} ({board.provider:<15}) -> {len(board_offers)} match(es) with full description"
                            )
                        emitted: list[JobOffer] = []
                        with lock:
                            for offer in board_offers:
                                if jobs_limit and len(collected) >= jobs_limit:
                                    stop_event.set()
                                    break
                                collected.append(offer)
                                emitted.append(offer)
                            if jobs_limit and len(collected) >= jobs_limit:
                                stop_event.set()
                        if self._on_offer is not None:
                            for offer in emitted:
                                self._on_offer(offer)

                if boards:
                    with ThreadPoolExecutor(max_workers=workers) as ex:
                        futures = [ex.submit(_board_worker) for _ in range(workers)]
                        for fut in futures:
                            fut.result()
                if offline_exc:
                    offline_exc[0].partial_offers = collected
                    raise offline_exc[0]
                if blocker_exc:
                    blocker_exc[0].partial_offers = collected
                    raise blocker_exc[0]

            # Single flat pool for all SmartRecruiters detail fetches (no nested executors).
            remaining_limit = (jobs_limit - len(collected)) if jobs_limit else 0
            if (
                all_sr_seeds
                and not self._is_stopped()
                and (not jobs_limit or remaining_limit > 0)
            ):
                sr_workers = compute_concurrency_plan(
                    config.scraper.concurrency,
                    source_profile="single_host_api",
                    min_delay_sec=0.3,
                    max_delay_sec=0.7,
                    active_sources=config.scraper.active_sources_count,
                    item_count=len(all_sr_seeds),
                    jobs_limit=remaining_limit,
                ).max_workers
                if sr_workers <= 1:
                    for idx, seed in enumerate(all_sr_seeds):
                        if self._is_stopped() or (jobs_limit and len(collected) >= jobs_limit):
                            break
                        if rate_limiter is not None and self.polite_delay is BaseScraper.polite_delay:
                            rate_limiter.wait_for(
                                seed["url"],
                                profile="single_host_api",
                                min_delay_sec=0.3,
                                max_delay_sec=0.7,
                                stop_event=self._stop_event,
                            )
                        elif idx > 0:
                            _interruptible_delay(self.polite_delay, 0.3, 0.7, self._stop_event)
                            if self._is_stopped():
                                break
                        try:
                            offer = self._fetch_sr_detail(
                                seed, config, filters, timeout_sec
                            )
                        except HumanInterventionRequiredError as exc:
                            exc.partial_offers = collected
                            raise
                        if offer is not None:
                            collected.append(offer)
                            if self._on_offer is not None:
                                self._on_offer(offer)
                else:
                    sr_lock = threading.Lock()
                    sr_stop = threading.Event()
                    sr_iter = iter(all_sr_seeds)
                    sr_blocker: list[HumanInterventionRequiredError] = []

                    def _sr_worker() -> None:
                        reqs = 0
                        while True:
                            if self._is_stopped() or sr_stop.is_set():
                                return
                            with sr_lock:
                                if (
                                    self._is_stopped()
                                    or sr_stop.is_set()
                                    or (jobs_limit and len(collected) >= jobs_limit)
                                ):
                                    return
                                seed = next(sr_iter, None)
                            if seed is None:
                                return
                            sr_detail_url = (
                                f"https://api.smartrecruiters.com/v1/companies/{seed['slug']}/postings/{seed['id']}"
                            )
                            if rate_limiter is not None and self.polite_delay is BaseScraper.polite_delay:
                                rate_limiter.wait_for(
                                    sr_detail_url,
                                    profile="single_host_api",
                                    min_delay_sec=0.3,
                                    max_delay_sec=0.7,
                                    stop_event=self._stop_event,
                                )
                            elif reqs > 0:
                                _interruptible_delay(self.polite_delay, 0.3, 0.7, self._stop_event)
                            if self._is_stopped() or sr_stop.is_set():
                                return
                            reqs += 1
                            try:
                                offer = self._fetch_sr_detail(
                                    seed, config, filters, timeout_sec, stop_event=sr_stop
                                )
                            except HumanInterventionRequiredError as exc:
                                with sr_lock:
                                    if not sr_blocker:
                                        sr_blocker.append(exc)
                                    sr_stop.set()
                                return
                            if offer is not None:
                                emit = False
                                with sr_lock:
                                    if not jobs_limit or len(collected) < jobs_limit:
                                        collected.append(offer)
                                        emit = True
                                    if jobs_limit and len(collected) >= jobs_limit:
                                        sr_stop.set()
                                if emit and self._on_offer is not None:
                                    self._on_offer(offer)

                    with ThreadPoolExecutor(max_workers=sr_workers) as ex:
                        futures = [ex.submit(_sr_worker) for _ in range(sr_workers)]
                        for fut in futures:
                            fut.result()
                    if sr_blocker:
                        sr_blocker[0].partial_offers = collected
                        raise sr_blocker[0]
        finally:
            self._close_sessions()

        if jobs_limit and len(collected) > jobs_limit:
            collected = collected[:jobs_limit]

        self._info(f"[ats] Total collected: {len(collected)} full-description France offer(s).")
        return collected
