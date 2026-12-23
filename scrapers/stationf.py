"""STATION F job board scraper powered by Scrapling.

Strictly respects `https://jobs.stationf.co/robots.txt` (`Allow: /`):
- Dynamically parses Station F's public read-only Algolia search configuration from `/search`
  (never hardcodes any API key).
- Paginates the public Algolia job index (`wk_cms_jobs_<suffix>`) with polite delays.
- Fetches SSR job detail pages (`/companies/<org>/jobs/<slug>`) in parallel with auto AIMD
  concurrency, skipping company boilerplate sections to keep Layer-3 fuzzy dedup accurate.
- Uses incremental resume-skipping, `on_offer` streaming, cooperative `stop_event`
  cancellation, and detection-only anti-bot pauses (`stealthy_headers=False`).
"""

from __future__ import annotations

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Optional

from scrapling.fetchers import (
    Fetcher,
    Fetcher as _REAL_FETCHER,
    FetcherSession,
)
from scrapling.parser import Selector

from core.concurrency import (
    AdaptiveConcurrencyController,
    compute_concurrency_plan,
)
from core.dedup import canonicalize_url, compute_content_hash, detect_language
from core.extractor import extract_offer_metadata
from core.filters import (
    exceeds_max_years,
    filter_detailed_offer,
    filter_listing_candidate,
    filters_from_config,
    is_france_country,
)
from core.geo import fold_accents, infer_contract_from_text
from core.models import JobOffer, JobStatus, SearchConfig
from scrapers.base import (
    BaseScraper,
    DEFAULT_BROWSER_HEADERS,
    HumanInterventionRequiredError,
    NetworkOfflineError,
    ScraplingHttpClient,
    ScrapingCancelledError,
    _interruptible_delay,
    detect_http_blocker,
    node_text,
    normalize_iso_date,
    response_html,
    run_parallel_detail_fetch,
)

_STATIONF_BASE_URL = "https://jobs.stationf.co"
_ALGOLIA_APP_ID_RE = re.compile(
    r"""["']?algoliaAppId["']?\s*[:=]\s*["']([^"']+)["']""",
    re.IGNORECASE,
)
_ALGOLIA_INDEX_SUFFIX_RE = re.compile(
    r"""["']?algoliaIndexSuffix["']?\s*[:=]\s*["']([^"']+)["']""",
    re.IGNORECASE,
)
_ALGOLIA_API_KEY_FALLBACK_RE = re.compile(
    r"""id=["']algolia_api_key["'][^>]*value=["']([^"']+)["']""",
    re.IGNORECASE,
)

_SF_CONTRACT_MAP = {
    "FULL_TIME": "CDI",
    "CDI": "CDI",
    "PERMANENT": "CDI",
    "TEMPORARY": "CDD",
    "FIXED_TERM": "CDD",
    "CDD": "CDD",
    "INTERNSHIP": "Stage",
    "STAGE": "Stage",
    "APPRENTICESHIP": "Alternance",
    "ALTERNANCE": "Alternance",
    "FREELANCE": "Freelance",
    "CONTRACTOR": "Freelance",
    "VIE": "VIE",
}

_BOILERPLATE_HEADINGS = {
    "a propos",
    "about",
    "about us",
    "about the company",
    "l entreprise",
    "qui sommes nous",
}


def _normalize_heading(text: str) -> str:
    folded = fold_accents((text or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", folded).strip()


def _response_json_raw(resp: Any) -> Any:
    """Decode JSON strictly from raw response bytes (never lxml-wrapped html_content)."""
    body = getattr(resp, "body", b"")
    if isinstance(body, (bytes, bytearray)) and body:
        return json.loads(body.decode("utf-8", errors="replace"))
    if isinstance(body, str) and body.strip():
        return json.loads(body)
    if callable(getattr(resp, "json", None)):
        return resp.json()
    raise ValueError("Empty Algolia API response body")


def _extract_office_location(hit: dict[str, Any]) -> tuple[str, str]:
    """Return (location, address_country) from Station F office/offices, preferring FR."""
    candidates: list[dict[str, Any]] = []
    primary = hit.get("office")
    if isinstance(primary, dict):
        candidates.append(primary)
    extra = hit.get("offices")
    if isinstance(extra, list):
        for item in extra:
            if isinstance(item, dict):
                candidates.append(item)

    if not candidates:
        return "", ""

    chosen: Optional[dict[str, Any]] = None
    for off in candidates:
        cc = str(off.get("country_code") or "").strip().upper()
        country = str(off.get("country") or "").strip()
        if cc == "FR" or country.lower() == "france":
            chosen = off
            break
    if chosen is None:
        chosen = candidates[0]

    city = str(chosen.get("city") or "").strip()
    state = str(chosen.get("state") or "").strip()
    country_code = str(chosen.get("country_code") or "").strip().upper()
    country = str(chosen.get("country") or "").strip()

    if not country_code and country.lower() == "france":
        country_code = "FR"

    if city and state and country_code != "FR" and city.lower() != state.lower():
        location = f"{city}, {state}"
    elif city:
        location = city
    elif state:
        location = state
    elif country:
        location = country
    else:
        location = country_code

    return location, country_code


def _format_experience_hint(raw_min: Any) -> str:
    """Convert numeric Algolia `experience_level_minimum` to a normalized filter hint."""
    if raw_min is None or raw_min == "":
        return ""
    try:
        val = float(raw_min)
    except (TypeError, ValueError):
        return ""
    if val < 0:
        return ""
    if val <= 0.5:
        return "moins d'1 an"
    if val >= 1.0 and val.is_integer():
        return f"{int(val)}+ years"
    return f"{val:.1f}+ years"


def _normalize_stationf_contract(raw_contract: Any, title: str = "") -> str:
    """Determine contract type, preferring explicit title hints over generic values."""
    title_inferred = infer_contract_from_text(title)
    if title_inferred:
        return title_inferred
    token = str(raw_contract or "").strip().upper()
    if token in _SF_CONTRACT_MAP:
        return _SF_CONTRACT_MAP[token]
    return infer_contract_from_text(token)


def extract_stationf_algolia_config(html: str) -> dict[str, str]:
    """Dynamically extract Station F's public read-only Algolia config from `/search` HTML."""
    raw_html = html or ""
    app_match = _ALGOLIA_APP_ID_RE.search(raw_html)
    suffix_match = _ALGOLIA_INDEX_SUFFIX_RE.search(raw_html)

    app_id = app_match.group(1).strip() if app_match else ""
    suffix = suffix_match.group(1).strip() if suffix_match else ""

    api_key = ""
    if raw_html:
        doc = Selector(raw_html)
        key_nodes = doc.css("#algolia_api_key")
        if key_nodes:
            api_key = str((key_nodes[0].attrib or {}).get("value") or "").strip()
    if not api_key:
        key_match = _ALGOLIA_API_KEY_FALLBACK_RE.search(raw_html)
        api_key = key_match.group(1).strip() if key_match else ""

    missing = []
    if not app_id:
        missing.append("algoliaAppId")
    if not suffix:
        missing.append("algoliaIndexSuffix")
    if not api_key:
        missing.append("#algolia_api_key")
    if missing:
        raise RuntimeError(
            f"Could not extract Station F Algolia config from /search HTML (missing: {', '.join(missing)})"
        )

    return {
        "app_id": app_id,
        "index_name": f"wk_cms_jobs_{suffix}",
        "api_key": api_key,
    }


def parse_stationf_hit(
    hit: dict[str, Any],
    base_url: str = _STATIONF_BASE_URL,
) -> Optional[dict[str, str]]:
    """Parse one Station F Algolia hit into a normalized offer seed dict."""
    if not isinstance(hit, dict):
        return None

    org = hit.get("organization") if isinstance(hit.get("organization"), dict) else {}
    org_slug = str(org.get("slug") or "").strip()
    org_name = str(org.get("name") or "").strip()
    job_slug = str(hit.get("slug") or "").strip()
    title = str(hit.get("name") or "").strip()

    if not (org_slug and job_slug and title):
        return None

    ref = str(hit.get("reference") or "").strip()
    obj_id = str(hit.get("objectID") or "").strip()
    job_id = f"sf-{ref or obj_id or job_slug}"
    url = canonicalize_url(f"{base_url.rstrip('/')}/companies/{org_slug}/jobs/{job_slug}")
    location, address_country = _extract_office_location(hit)
    contract_type = _normalize_stationf_contract(hit.get("contract_type"), title=title)
    experience_hint = _format_experience_hint(hit.get("experience_level_minimum"))
    posted_date = normalize_iso_date(hit.get("published_at"))
    language = str(hit.get("language") or "").strip().lower()

    return {
        "job_id": job_id,
        "url": url,
        "title": title,
        "company": org_name,
        "location": location,
        "address_country": address_country,
        "contract_type": contract_type,
        "experience_hint": experience_hint,
        "posted_date": posted_date,
        "language": language,
    }


def parse_stationf_detail_page(
    html: str,
    url: str,
    seed: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """Parse a Station F SSR detail page (`/companies/<org>/jobs/<slug>`)."""
    seed = seed or {}
    canon_url = canonicalize_url(url)
    doc = Selector(html or "")

    job_id = str(seed.get("job_id") or "").strip()
    if not job_id:
        slug_part = canon_url.rsplit("/", 1)[-1]
        job_id = f"sf-{slug_part}" if slug_part else ""

    title = str(seed.get("title") or "").strip()
    if not title:
        h1_nodes = doc.css("h1")
        if h1_nodes:
            title = node_text(h1_nodes[0])

    company = str(seed.get("company") or "").strip()
    location = str(seed.get("location") or "").strip()
    address_country = str(seed.get("address_country") or "").strip()
    posted_date = str(seed.get("posted_date") or "").strip()
    experience_hint = str(seed.get("experience_hint") or "").strip()

    contract_type = str(seed.get("contract_type") or "").strip()
    if not contract_type:
        header_nodes = doc.css(".job-header")
        if header_nodes:
            contract_type = infer_contract_from_text(node_text(header_nodes[0]))
    if not contract_type and title:
        contract_type = infer_contract_from_text(title)

    # Extract `.job-content.text-formated` sections, skipping boilerplate company intros
    # when at least one role-specific section is present (protects Layer-3 fuzzy dedup).
    all_sections: list[str] = []
    role_sections: list[str] = []
    for sec in doc.css(".job-content.text-formated"):
        raw_text = str(
            sec.get_all_text(
                separator="\n",
                strip=True,
                ignore_tags=("script", "style", "noscript", "svg"),
            )
            or ""
        )
        lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
        cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
        if not cleaned:
            continue
        all_sections.append(cleaned)

        h2_nodes = sec.css("h2")
        heading_norm = _normalize_heading(node_text(h2_nodes[0])) if h2_nodes else ""
        if heading_norm not in _BOILERPLATE_HEADINGS:
            role_sections.append(cleaned)

    chosen_sections = role_sections if role_sections else all_sections
    description = "\n\n".join(chosen_sections).strip()

    if not description:
        for sel in ("main", "article", "body"):
            nodes = doc.css(sel)
            if nodes:
                raw_fallback = str(
                    nodes[0].get_all_text(
                        separator="\n",
                        strip=True,
                        ignore_tags=("script", "style", "noscript", "svg", "nav", "header", "footer"),
                    )
                    or ""
                )
                lines = [ln.strip() for ln in raw_fallback.splitlines() if ln.strip()]
                description = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
                if description:
                    break

    extracted = extract_offer_metadata(
        description=description,
        title=title,
        html=html,
        source="stationf",
        experience_hint=experience_hint,
    )

    return {
        "job_id": job_id,
        "url": canon_url,
        "title": title,
        "company": company,
        "location": location,
        "address_country": address_country,
        "contract_type": contract_type,
        "posted_date": posted_date,
        "description": description,
        "language": str(seed.get("language") or "").strip().lower(),
        **extracted,
    }


def _seed_to_partial_offer(seed: dict[str, str], source_name: str) -> JobOffer:
    return JobOffer(
        job_id=seed["job_id"],
        source=source_name,
        title=seed["title"],
        company=seed["company"],
        location=seed["location"],
        contract_type=seed["contract_type"],
        posted_date=seed["posted_date"],
        url=seed["url"],
        description="",
        language=seed.get("language") or detect_language(seed["title"], default="en"),
        fetched_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        content_hash="",
        status=JobStatus.NEW.value,
    )


class StationFScraper(BaseScraper):
    """STATION F scraper using dynamic Algolia discovery + SSR detail pages."""

    source_name = "stationf"

    def scrape(
        self,
        config: SearchConfig,
        max_pages: Optional[int] = None,
        max_jobs: Optional[int] = None,
        keyword_override: Optional[str] = None,
        listing_only: Optional[bool] = None,
    ) -> list[JobOffer]:
        if self._is_stopped():
            return []

        raw_pages = config.scraper.max_pages if max_pages is None else max_pages
        pages_limit = raw_pages if (raw_pages and raw_pages > 0) else 0
        raw_jobs = config.scraper.max_jobs_per_run if max_jobs is None else max_jobs
        jobs_limit = raw_jobs if (raw_jobs and raw_jobs > 0) else 0
        fetch_details = (
            (not listing_only)
            if listing_only is not None
            else bool(config.stationf_fetch_details)
        )
        timeout_sec = max(15.0, config.scraper.timeout_ms / 1000.0)
        filters = filters_from_config(config)
        checkpoint = self._checkpoint

        def _discover_stage_a() -> tuple[list[dict[str, str]], Optional[HumanInterventionRequiredError]]:
            # Stage A.1: Fetch `/search` to discover the public read-only Algolia config dynamically.
            self._info(f"[stationf] Fetching search page config: {config.stationf_search_url}")
            search_resp = Fetcher.get(
                config.stationf_search_url,
                headers=DEFAULT_BROWSER_HEADERS,
                stealthy_headers=False,
                timeout=timeout_sec,
            )
            search_status = int(getattr(search_resp, "status", 0) or 0)
            search_html = response_html(search_resp)
            blocker = detect_http_blocker(search_status, search_html, config.stationf_search_url)
            if blocker:
                raise HumanInterventionRequiredError(
                    reason=blocker,
                    url=config.stationf_search_url,
                )
            if search_status >= 400:
                raise RuntimeError(
                    f"HTTP {search_status} while fetching Station F search page: {config.stationf_search_url}"
                )

            algolia_cfg = extract_stationf_algolia_config(search_html)
            algolia_url = (
                f"https://{algolia_cfg['app_id'].lower()}-dsn.algolia.net"
                f"/1/indexes/{algolia_cfg['index_name']}/query"
            )
            algolia_headers = {
                **DEFAULT_BROWSER_HEADERS,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-Algolia-Application-Id": algolia_cfg["app_id"],
                "X-Algolia-API-Key": algolia_cfg["api_key"],
                "Origin": _STATIONF_BASE_URL,
                "Referer": config.stationf_search_url,
            }

            if self._is_stopped():
                return [], None

            seeds_by_url: dict[str, dict[str, str]] = {}
            query_str = (keyword_override or "").strip()
            alg_blocker: Optional[HumanInterventionRequiredError] = None
            use_algolia_session = Fetcher is _REAL_FETCHER
            rate_limiter = config.scraper.rate_limiter
            net_guard = config.scraper.network_guard

            def _process_algolia_hits(hits: list[Any], page_idx: int, nb_pages_val: Optional[int]) -> int:
                kept = 0
                for hit in hits:
                    seed = parse_stationf_hit(hit, base_url=_STATIONF_BASE_URL)
                    if not seed:
                        continue
                    canon = seed["url"]
                    if canon in seeds_by_url:
                        continue
                    if (
                        filters.france_only
                        and seed["address_country"]
                        and not is_france_country(seed["address_country"])
                    ):
                        continue
                    decision = filter_listing_candidate(
                        title=seed["title"],
                        company=seed["company"],
                        location=seed["location"],
                        contract_type=seed["contract_type"],
                        posted_date=seed["posted_date"],
                        filters=filters,
                        keyword_override=keyword_override,
                    )
                    if not decision.keep:
                        continue
                    if exceeds_max_years("", filters.max_years_required, experience_hint=seed["experience_hint"]):
                        continue
                    if decision.location:
                        seed["location"] = decision.location
                    seeds_by_url[canon] = seed
                    kept += 1
                self._info(
                    f"[stationf] Algolia page {page_idx + 1}/{nb_pages_val or '?'}: "
                    f"{len(hits)} hit(s), {kept} matched filters"
                )
                return kept

            def _fetch_algolia_page(page_idx: int, session_obj: Any = None) -> tuple[list[Any], Optional[int]]:
                payload = {
                    "query": query_str,
                    "hitsPerPage": 100,
                    "page": page_idx,
                }
                recovered = 0
                while True:
                    if net_guard is not None and not net_guard.wait_if_offline():
                        raise NetworkOfflineError(reason="Internet connection lost", url=algolia_url)
                    try:
                        if session_obj is not None:
                            resp = session_obj.post(algolia_url, json=payload)
                        else:
                            resp = Fetcher.post(
                                algolia_url,
                                headers=algolia_headers,
                                json=payload,
                                stealthy_headers=False,
                                timeout=timeout_sec,
                            )
                        break
                    except (HumanInterventionRequiredError, ScrapingCancelledError, NetworkOfflineError):
                        raise
                    except Exception as exc:
                        if net_guard is not None:
                            action = net_guard.handle_connection_error(exc, self.source_name)
                            if action == "offline_timeout":
                                raise NetworkOfflineError(
                                    reason="Internet connection lost querying Station F Algolia",
                                    url=algolia_url,
                                ) from exc
                            if action == "recovered" and recovered < 5:
                                recovered += 1
                                continue
                        raise
                status_code = int(getattr(resp, "status", 0) or 0)
                raw_text = ""
                raw_body = getattr(resp, "body", b"")
                if isinstance(raw_body, (bytes, bytearray)):
                    raw_text = raw_body.decode("utf-8", errors="replace")
                elif isinstance(raw_body, str):
                    raw_text = raw_body
                blocker_msg = detect_http_blocker(status_code, raw_text, algolia_url)
                if blocker_msg:
                    raise HumanInterventionRequiredError(
                        reason=blocker_msg,
                        url=algolia_url,
                    )
                if status_code >= 400:
                    raise RuntimeError(f"HTTP {status_code} while querying Station F Algolia index")
                data = _response_json_raw(resp)
                hits = data.get("hits") if isinstance(data, dict) else None
                nb = int(data["nbPages"]) if isinstance(data, dict) and isinstance(data.get("nbPages"), int) else None
                return (hits if isinstance(hits, list) else []), nb

            def _pace_algolia(page_idx: int) -> None:
                if (
                    rate_limiter is not None
                    and self.polite_delay is BaseScraper.polite_delay
                    and (config.scraper.min_delay_sec > 0.0 or config.scraper.max_delay_sec > 0.0)
                ):
                    rate_limiter.wait_for(
                        algolia_url,
                        profile="single_host_api",
                        min_delay_sec=config.scraper.min_delay_sec,
                        max_delay_sec=config.scraper.max_delay_sec,
                        stop_event=self._stop_event,
                    )
                elif page_idx > 0:
                    _interruptible_delay(
                        self.polite_delay,
                        config.scraper.min_delay_sec,
                        config.scraper.max_delay_sec,
                        self._stop_event,
                    )

            nb_pages: Optional[int] = None
            hits0: list[Any] = []
            if not self._is_stopped():
                try:
                    if use_algolia_session:
                        with FetcherSession(
                            headers=algolia_headers,
                            stealthy_headers=False,
                            timeout=timeout_sec,
                            retries=1,
                        ) as alg_session:
                            hits0, nb_pages = _fetch_algolia_page(0, session_obj=alg_session)
                    else:
                        hits0, nb_pages = _fetch_algolia_page(0, session_obj=None)
                except HumanInterventionRequiredError as exc:
                    alg_blocker = exc
                    hits0 = []
                if hits0:
                    _process_algolia_hits(hits0, 0, nb_pages)

            if alg_blocker is None and hits0 and not self._is_stopped():
                if nb_pages is not None:
                    target_pages = min(nb_pages, pages_limit) if pages_limit > 0 else nb_pages
                else:
                    target_pages = pages_limit if pages_limit > 0 else 0

                remaining_pages = list(range(1, target_pages)) if target_pages > 1 else []
                if remaining_pages and config.scraper.concurrency != 1 and len(remaining_pages) >= 2:
                    alg_workers = compute_concurrency_plan(
                        config.scraper.concurrency,
                        source_profile="single_host_api",
                        min_delay_sec=config.scraper.min_delay_sec,
                        max_delay_sec=config.scraper.max_delay_sec,
                        active_sources=config.scraper.active_sources_count,
                        item_count=len(remaining_pages),
                    ).max_workers
                    alg_lock = threading.Lock()
                    alg_stop = threading.Event()
                    page_iter = iter(remaining_pages)
                    page_hits: dict[int, list[Any]] = {}
                    alg_err: list[HumanInterventionRequiredError] = []

                    def _alg_worker() -> None:
                        session_ctx = (
                            FetcherSession(
                                headers=algolia_headers,
                                stealthy_headers=False,
                                timeout=timeout_sec,
                                retries=1,
                            )
                            if use_algolia_session
                            else None
                        )
                        sess = session_ctx.__enter__() if session_ctx is not None else None
                        try:
                            while not (self._is_stopped() or alg_stop.is_set()):
                                with alg_lock:
                                    if self._is_stopped() or alg_stop.is_set():
                                        return
                                    p_idx = next(page_iter, None)
                                if p_idx is None:
                                    return
                                _pace_algolia(p_idx)
                                if self._is_stopped() or alg_stop.is_set():
                                    return
                                try:
                                    p_hits, _ = _fetch_algolia_page(p_idx, session_obj=sess)
                                except HumanInterventionRequiredError as exc:
                                    with alg_lock:
                                        if not alg_err:
                                            alg_err.append(exc)
                                        alg_stop.set()
                                    return
                                if p_hits:
                                    with alg_lock:
                                        page_hits[p_idx] = p_hits
                        finally:
                            if session_ctx is not None:
                                try:
                                    session_ctx.__exit__(None, None, None)
                                except Exception:
                                    pass

                    with ThreadPoolExecutor(max_workers=alg_workers) as ex:
                        futs = [ex.submit(_alg_worker) for _ in range(alg_workers)]
                        for fut in futs:
                            fut.result()
                    for p_idx in sorted(page_hits):
                        _process_algolia_hits(page_hits[p_idx], p_idx, nb_pages)
                    if alg_err:
                        alg_blocker = alg_err[0]
                else:
                    page = 1
                    session_ctx = (
                        FetcherSession(
                            headers=algolia_headers,
                            stealthy_headers=False,
                            timeout=timeout_sec,
                            retries=1,
                        )
                        if use_algolia_session
                        else None
                    )
                    sess = session_ctx.__enter__() if session_ctx is not None else None
                    try:
                        while not self._is_stopped():
                            if pages_limit > 0 and page >= pages_limit:
                                break
                            if nb_pages is not None and page >= nb_pages:
                                break
                            _pace_algolia(page)
                            if self._is_stopped():
                                break
                            try:
                                p_hits, p_nb = _fetch_algolia_page(page, session_obj=sess)
                            except HumanInterventionRequiredError as exc:
                                alg_blocker = exc
                                break
                            if not p_hits:
                                break
                            if p_nb is not None:
                                nb_pages = p_nb
                            _process_algolia_hits(p_hits, page, nb_pages)
                            page += 1
                    finally:
                        if session_ctx is not None:
                            try:
                                session_ctx.__exit__(None, None, None)
                            except Exception:
                                pass

            found = list(seeds_by_url.values())
            found.sort(key=lambda s: s.get("posted_date") or "", reverse=True)
            self._info(
                f"[stationf] Pre-filtered {len(found)} candidate offer(s) "
                f"(fetch_details={fetch_details})."
            )
            return found, alg_blocker

        resumed_stage_a = bool(
            fetch_details
            and checkpoint is not None
            and checkpoint.is_unit_done(self.source_name, "stage_a_done")
        )
        if resumed_stage_a and checkpoint is not None:
            matched_seeds = checkpoint.load_pending_candidates(self.source_name)
            algolia_blocker = None
            self._info(
                f"[stationf] Resuming from checkpoint — skipping Stage A Algolia "
                f"({len(matched_seeds)} pending candidate(s))."
            )
        else:
            matched_seeds, algolia_blocker = _discover_stage_a()

        if algolia_blocker is not None:
            algolia_blocker.partial_offers = [
                _seed_to_partial_offer(s, self.source_name) for s in matched_seeds
            ]
            raise algolia_blocker

        accepted_langs = {l.strip().lower() for l in (filters.languages_accepted or [])}

        if not fetch_details:
            collected: list[JobOffer] = []
            for seed in matched_seeds:
                if self._is_stopped() or (jobs_limit and len(collected) >= jobs_limit):
                    break
                lang = seed.get("language") or detect_language(seed["title"], default="en")
                if accepted_langs and lang not in accepted_langs:
                    continue
                offer = _seed_to_partial_offer(seed, self.source_name)
                offer.language = lang
                collected.append(offer)
                if self._on_offer is not None:
                    self._on_offer(offer)
            return collected

        if self._is_stopped():
            return []

        # Stage B: Fetch SSR detail pages in parallel with incremental skipping & auto AIMD.
        candidates = matched_seeds
        if self._known_described_urls or self._cached_skip_urls:
            before_count = len(candidates)
            candidates = [s for s in candidates if not self._should_skip_url(s["url"])]
            skipped_existing = before_count - len(candidates)
            if skipped_existing > 0:
                self._info(
                    f"[stationf] Skipping {skipped_existing} already-saved/cached offer(s)."
                )

        if not resumed_stage_a and checkpoint is not None:
            checkpoint.save_candidates(
                self.source_name,
                [(canonicalize_url(s["url"]), s) for s in candidates],
            )
            checkpoint.mark_unit_done(self.source_name, "stage_a_done")

        if not candidates:
            return []

        def _client_factory() -> ScraplingHttpClient:
            return ScraplingHttpClient(
                session_factory=FetcherSession,
                headers=DEFAULT_BROWSER_HEADERS,
                timeout_sec=timeout_sec,
                min_delay_sec=config.scraper.min_delay_sec,
                max_delay_sec=config.scraper.max_delay_sec,
                delay_fn=self.polite_delay,
                log_fn=self._info,
                source_label=self.source_name,
                stop_event=self._stop_event,
                rate_limiter=config.scraper.rate_limiter,
                rate_limit_profile="single_host_html",
                network_guard=config.scraper.network_guard,
            )

        def _process_candidate(
            client: ScraplingHttpClient,
            idx: int,
            total: int,
            seed: dict[str, str],
        ) -> Optional[JobOffer]:
            canon_url = canonicalize_url(seed["url"])
            self._info(
                f"[stationf] Fetching detail {idx}/{total}: "
                f"{seed['company'] or 'Startup'} — {seed['title']}"
            )
            try:
                det_html = client.get(seed["url"])
            except RuntimeError as exc:
                msg = str(exc)
                if "HTTP 404" in msg or "HTTP 410" in msg:
                    self._info(f"[stationf]   skipped closed/removed offer ({msg})")
                    self._record_outcome(canon_url, "NOT_FOUND", msg)
                    if checkpoint is not None:
                        checkpoint.mark_candidate(self.source_name, canon_url, "SKIPPED")
                    return None
                raise

            parsed = parse_stationf_detail_page(det_html, seed["url"], seed=seed)
            desc = parsed["description"]
            lang = detect_language(
                desc or parsed["title"],
                default=parsed.get("language") or "en",
            )
            detail_decision = filter_detailed_offer(
                title=parsed["title"],
                location=parsed["location"],
                address_country=str(parsed.get("address_country") or ""),
                contract_type=parsed["contract_type"],
                company=parsed["company"],
                posted_date=parsed["posted_date"],
                description=desc,
                language=lang,
                easy_apply=parsed["easy_apply"],
                years_required=parsed["years_required"],
                filters=filters,
                check_keywords=False,
            )
            if not detail_decision.keep:
                if "experience" in detail_decision.reason or "country" in detail_decision.reason:
                    self._info(f"[stationf]   skipped ({detail_decision.reason})")
                self._record_outcome(canon_url, "FILTERED", detail_decision.reason)
                if checkpoint is not None:
                    checkpoint.mark_candidate(self.source_name, canon_url, "SKIPPED")
                return None
            if detail_decision.location:
                parsed["location"] = detail_decision.location

            if checkpoint is not None:
                checkpoint.mark_candidate(self.source_name, canon_url, "DONE")

            return JobOffer(
                job_id=parsed["job_id"],
                source=self.source_name,
                title=parsed["title"],
                company=parsed["company"],
                location=parsed["location"],
                contract_type=parsed["contract_type"],
                posted_date=parsed["posted_date"],
                url=parsed["url"],
                description=desc,
                language=lang,
                fetched_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                content_hash=compute_content_hash(desc) if desc else "",
                status=JobStatus.NEW.value,
                easy_apply=parsed["easy_apply"],
                years_required=parsed["years_required"],
                required_languages=parsed["required_languages"],
                language_levels=parsed["language_levels"],
            )

        detail_plan = compute_concurrency_plan(
            config.scraper.concurrency,
            source_profile="single_host_html",
            min_delay_sec=config.scraper.min_delay_sec,
            max_delay_sec=config.scraper.max_delay_sec,
            active_sources=config.scraper.active_sources_count,
            item_count=len(candidates),
            jobs_limit=jobs_limit,
        )
        if detail_plan.mode == "auto":
            self._info(
                f"[auto-threads] stationf: start={detail_plan.initial_workers}, "
                f"max={detail_plan.max_workers} ({detail_plan.reason})"
            )
        controller = AdaptiveConcurrencyController(
            detail_plan,
            log_fn=self._info,
            source_label=self.source_name,
        )

        collected = run_parallel_detail_fetch(
            candidates,
            concurrency=config.scraper.concurrency,
            jobs_limit=jobs_limit,
            client_factory=_client_factory,
            process_item=_process_candidate,
            on_offer=self._on_offer,
            preserve_unfetched_items=True,
            log_fn=self._info,
            source_label=self.source_name,
            stop_event=self._stop_event,
            controller=controller,
        )
        self._info(f"[stationf] Total collected: {len(collected)} full-description France offer(s).")
        return collected
