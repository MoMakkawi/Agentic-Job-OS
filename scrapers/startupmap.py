"""StartupMap scraper powered by Scrapling (official sitemaps + SSR HTML/JSON-LD).

Strictly respects `https://startupmap.one/robots.txt`:
- Uses ONLY public sitemaps (`sitemap.xml`, `sitemap-jobs.xml`), SSR hub pages
  (`/jobs/<place>` and `/jobs/<place>/<role>`), and SSR job detail pages (`/job/<slug>-<id>`).
- NEVER calls `/api`, which is explicitly disallowed in `robots.txt`.
- Uses polite delays, auto AIMD concurrency, incremental resume-skipping, cooperative
  `stop_event` cancellation, and detection-only anti-bot pauses.
"""

from __future__ import annotations

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import urljoin

from scrapling.fetchers import Fetcher, FetcherSession
from scrapling.parser import Selector

from core.concurrency import (
    AdaptiveConcurrencyController,
    compute_concurrency_plan,
)
from core.dedup import canonicalize_url, compute_content_hash, detect_language
from core.extractor import extract_offer_metadata
from core.filters import (
    JobFilters,
    filter_detailed_offer,
    filter_listing_candidate,
    filters_from_config,
)
from core.geo import (
    fold_and_slugify,
    has_foreign_marker,
    humanize_french_location,
    infer_contract_from_text,
    is_in_france,
    keyword_matches_text,
)
from core.models import JobOffer, JobStatus, SearchConfig
from scrapers.base import (
    BaseScraper,
    DEFAULT_BROWSER_HEADERS,
    HumanInterventionRequiredError,
    SITEMAP_NS,
    ScraplingHttpClient,
    ScrapingCancelledError,
    fetch_sitemap_xml,
    find_job_posting_jsonld,
    format_jsonld_location,
    html_to_clean_text,
    node_text,
    normalize_iso_date,
    run_parallel_detail_fetch,
)

_SM_JOB_URL_RE = re.compile(
    r"^https?://(?:www\.)?startupmap\.one/job/([^/?#]+)$",
    re.IGNORECASE,
)
_SM_HUB_URL_RE = re.compile(
    r"^https?://(?:www\.)?startupmap\.one/jobs(?:/([^/?#]+)(?:/([^/?#]+))?)?$",
    re.IGNORECASE,
)
_SM_ID_SUFFIX_RE = re.compile(r"-([a-z0-9]{8,12})$", re.IGNORECASE)

_SM_EMPLOYMENT_TYPE_MAP = {
    "CDI": "CDI",
    "PERMANENT": "CDI",
    "FULL_TIME": "CDI",
    "FULL-TIME": "CDI",
    "FULL TIME": "CDI",
    "CDD": "CDD",
    "TEMPORARY": "CDD",
    "FIXED_TERM": "CDD",
    "FIXED-TERM": "CDD",
    "FIXED TERM": "CDD",
    "STAGE": "Stage",
    "INTERN": "Stage",
    "INTERNSHIP": "Stage",
    "ALTERNANCE": "Alternance",
    "APPRENTICE": "Alternance",
    "APPRENTICESHIP": "Alternance",
    "FREELANCE": "Freelance",
    "CONTRACTOR": "Freelance",
    "CONTRACT": "CDD",
}

_GENERIC_KW_TOKENS = {
    "manager", "chef", "charge", "chargee", "de", "du", "des", "la", "le", "les",
    "en", "et", "of", "the", "and", "for", "a", "d", "lead", "head", "senior", "junior",
    "owner", "specialist", "associate", "coordinator", "analyst", "engineer",
}

_NON_ROLE_SUB_HUBS = {"visa-sponsorship", "equity"}


def extract_startupmap_job_id(url: str) -> str:
    """Extract normalized StartupMap job_id ('sm-<id>') from a /job/<slug>-<id> URL."""
    canon = canonicalize_url(url)
    m = _SM_JOB_URL_RE.match(canon)
    if not m:
        return ""
    slug = m.group(1)
    id_match = _SM_ID_SUFFIX_RE.search(slug)
    if id_match:
        return f"sm-{id_match.group(1).lower()}"
    return f"sm-{slug[:60].lower()}"


def _strip_job_id_suffix(slug: str) -> str:
    return _SM_ID_SUFFIX_RE.sub("", (slug or "").strip()).strip("-")


def _normalize_sm_employment_type(raw: Any, title: str = "") -> str:
    """Determine contract type, preferring explicit title hints over generic JSON-LD values."""
    title_inferred = infer_contract_from_text(title)
    if title_inferred:
        return title_inferred

    if not raw:
        return ""
    values = raw if isinstance(raw, list) else [raw]
    for item in values:
        token = str(item or "").strip().upper()
        if not token or token in ("PART_TIME", "PART-TIME", "PART TIME", "OTHER"):
            continue
        if token in _SM_EMPLOYMENT_TYPE_MAP:
            return _SM_EMPLOYMENT_TYPE_MAP[token]
        inferred = infer_contract_from_text(token)
        if inferred:
            return inferred
    return ""


def _keyword_domain_tokens(keywords: list[str]) -> set[str]:
    tokens: set[str] = set()
    for kw in keywords:
        slug = fold_and_slugify(kw)
        for tok in slug.split("-"):
            if len(tok) >= 2 and tok not in _GENERIC_KW_TOKENS:
                tokens.add(tok)
    return tokens


def select_startupmap_hub_urls(
    sitemap_locs: list[str],
    filters: JobFilters,
    keyword_override: Optional[str] = None,
) -> list[str]:
    """Select and prioritize StartupMap SSR hub URLs matching geography and target roles."""
    active_keywords = (
        [keyword_override.strip()]
        if keyword_override is not None and keyword_override.strip()
        else [k.strip() for k in (filters.keywords or []) if k.strip()]
    )
    domain_tokens = _keyword_domain_tokens(active_keywords)
    accepted_contracts = {c.strip().upper() for c in (filters.contract_types or []) if c.strip()}
    required_locs = {
        fold_and_slugify(loc) for loc in (filters.required_locations or []) if loc.strip()
    }
    preferred_locs = {
        fold_and_slugify(loc) for loc in (filters.locations or []) if loc.strip()
    }

    role_hubs: list[str] = []
    france_root_hubs: list[str] = []
    city_root_hubs: list[str] = []
    seen: set[str] = set()

    for raw_url in sitemap_locs:
        canon = canonicalize_url(raw_url)
        if not canon or canon in seen:
            continue
        m = _SM_HUB_URL_RE.match(canon)
        if not m:
            continue

        place = (m.group(1) or "").strip().lower()
        sub_slug = (m.group(2) or "").strip().lower()

        if not place:
            if not filters.france_only:
                seen.add(canon)
                city_root_hubs.append(canon)
            continue

        if filters.france_only:
            if place != "france" and not is_in_france(place)[0]:
                continue
            if required_locs and place != "france" and place not in required_locs:
                continue
        else:
            allowed_places = required_locs or preferred_locs
            if allowed_places and place not in allowed_places:
                continue

        if not sub_slug:
            seen.add(canon)
            if place == "france":
                france_root_hubs.append(canon)
            else:
                city_root_hubs.append(canon)
            continue

        if sub_slug in _NON_ROLE_SUB_HUBS:
            continue

        # Skip explicit contract sub-hubs excluded by filters.contract_types
        sub_contract = infer_contract_from_text(sub_slug)
        if accepted_contracts and sub_contract and sub_contract.upper() not in accepted_contracts:
            continue

        # Match sub-hub against keywords or meaningful domain tokens
        sub_tokens = set(fold_and_slugify(sub_slug).split("-"))
        matches_kw = (not active_keywords) or any(
            keyword_matches_text(kw, sub_slug) for kw in active_keywords
        )
        matches_domain = bool(domain_tokens.intersection(sub_tokens))
        if not (matches_kw or matches_domain):
            continue

        seen.add(canon)
        role_hubs.append(canon)

    # Order: matched role/category sub-hubs first (highest density), then /jobs/france, then cities.
    def _place_priority(url: str) -> tuple[int, str]:
        m = _SM_HUB_URL_RE.match(url)
        place = (m.group(1) or "").lower() if m else ""
        sub = (m.group(2) or "").lower() if m else ""
        if place == "france":
            return (0, sub)
        if place == "paris":
            return (1, sub)
        return (2, f"{place}/{sub}")

    role_hubs.sort(key=_place_priority)
    city_root_hubs.sort(key=_place_priority)
    ordered = role_hubs + france_root_hubs + city_root_hubs

    if not ordered and not filters.france_only:
        return ["https://startupmap.one/jobs"]
    return ordered


def _infer_location_from_hub_url(hub_url: str) -> str:
    m = _SM_HUB_URL_RE.match(canonicalize_url(hub_url))
    if not m or not m.group(1):
        return ""
    place = m.group(1).strip().lower()
    if place == "france":
        return "France"
    return humanize_french_location(place)


def parse_startupmap_hub_page(
    html: str,
    hub_url: str,
    base_url: str = "https://startupmap.one",
) -> list[dict[str, str]]:
    """Parse a StartupMap SSR hub page into normalized offer seed dicts."""
    doc = Selector(html or "")
    default_loc = _infer_location_from_hub_url(hub_url)
    seeds_by_url: dict[str, dict[str, str]] = {}

    # 1. HTML list items: <li><a href="/job/...">Title</a> at <a href="/startup/...">Company</a></li>
    for li in doc.css("li"):
        job_links = li.css('a[href*="/job/"]')
        if not job_links:
            continue
        link_el = job_links[0]
        href = str((link_el.attrib or {}).get("href") or "").strip()
        if not href:
            continue
        full_url = canonicalize_url(urljoin(base_url, href))
        job_id = extract_startupmap_job_id(full_url)
        if not job_id or full_url in seeds_by_url:
            continue
        title = node_text(link_el)
        company_links = li.css('a[href*="/startup/"]')
        company = node_text(company_links[0]) if company_links else ""
        if not title:
            continue
        seeds_by_url[full_url] = {
            "job_id": job_id,
            "url": full_url,
            "title": title,
            "company": company,
            "location": default_loc,
            "contract_type": infer_contract_from_text(title),
            "posted_date": "",
        }

    # 2. Supplement from Schema.org ItemList JSON-LD
    for script in doc.css('script[type="application/ld+json"]'):
        raw = str(script.text or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        nodes = data.get("@graph") if isinstance(data, dict) and isinstance(data.get("@graph"), list) else [data]
        for node in nodes:
            if not isinstance(node, dict) or node.get("@type") != "ItemList":
                continue
            for item in node.get("itemListElement") or []:
                if not isinstance(item, dict):
                    continue
                raw_url = str(item.get("url") or "").strip()
                if not raw_url:
                    continue
                full_url = canonicalize_url(urljoin(base_url, raw_url))
                job_id = extract_startupmap_job_id(full_url)
                if not job_id or full_url in seeds_by_url:
                    continue
                name = str(item.get("name") or "").strip()
                if " at " in name:
                    title, company = name.rsplit(" at ", 1)
                    title, company = title.strip(), company.strip()
                else:
                    title, company = name, ""
                if not title:
                    continue
                seeds_by_url[full_url] = {
                    "job_id": job_id,
                    "url": full_url,
                    "title": title,
                    "company": company,
                    "location": default_loc,
                    "contract_type": infer_contract_from_text(title),
                    "posted_date": "",
                }

    return list(seeds_by_url.values())


def parse_startupmap_detail_page(
    html: str,
    url: str,
    seed: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """Parse a StartupMap /job/... detail page using Schema.org JobPosting JSON-LD."""
    seed = seed or {}
    canon_url = canonicalize_url(url)
    doc = Selector(html or "")
    jp = find_job_posting_jsonld(doc)

    job_id = str(seed.get("job_id") or extract_startupmap_job_id(canon_url)).strip()
    title = str(seed.get("title") or "").strip()
    company = str(seed.get("company") or "").strip()
    location = str(seed.get("location") or "").strip()
    address_country = ""
    posted_date = str(seed.get("posted_date") or "").strip()
    description = ""

    if jp:
        if jp.get("title"):
            title = str(jp["title"]).strip()
        org = jp.get("hiringOrganization")
        if isinstance(org, dict) and org.get("name"):
            company = str(org["name"]).strip()
        elif isinstance(org, str) and org.strip():
            company = org.strip()

        jp_loc, address_country = format_jsonld_location(jp.get("jobLocation"))
        if jp_loc:
            location = jp_loc

        jp_date = normalize_iso_date(jp.get("datePosted"))
        if jp_date:
            posted_date = jp_date

        if jp.get("description"):
            description = html_to_clean_text(str(jp["description"]), unescape=True)

    # HTML fallbacks if JSON-LD is missing or partial
    if not title:
        h1_nodes = doc.css("h1")
        if h1_nodes:
            title = node_text(h1_nodes[0])
    if not company:
        comp_links = doc.css('a[href*="/startup/"]')
        if comp_links:
            company = node_text(comp_links[0])
    if not description:
        for sel in ("article", "main", "body"):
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

    contract_type = _normalize_sm_employment_type(
        jp.get("employmentType") if jp else None,
        title=title,
    ) or str(seed.get("contract_type") or "").strip()

    extracted = extract_offer_metadata(
        description=description,
        title=title,
        html=html,
        source="startupmap",
        jsonld=jp,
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
        **extracted,
    }


def _seed_from_jobs_sitemap_url(url: str, lastmod: str) -> Optional[dict[str, str]]:
    canon = canonicalize_url(url)
    m = _SM_JOB_URL_RE.match(canon)
    if not m:
        return None
    slug_no_id = _strip_job_id_suffix(m.group(1))
    if not slug_no_id:
        return None
    title = " ".join(w.capitalize() for w in slug_no_id.split("-") if w)
    return {
        "job_id": extract_startupmap_job_id(canon),
        "url": canon,
        "title": title,
        "company": "",
        "location": "",
        "contract_type": infer_contract_from_text(slug_no_id),
        "posted_date": normalize_iso_date(lastmod),
    }


class StartupMapScraper(BaseScraper):
    """StartupMap SSR hub + sitemap + JobPosting JSON-LD detail scraper."""

    source_name = "startupmap"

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
            else bool(config.startupmap_fetch_details)
        )
        timeout_sec = max(15.0, config.scraper.timeout_ms / 1000.0)
        filters = filters_from_config(config)
        checkpoint = self._checkpoint

        def _client_factory(profile: str = "single_host_html") -> ScraplingHttpClient:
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
                rate_limit_profile=profile,
                network_guard=config.scraper.network_guard,
            )

        resumed_stage_a = bool(
            fetch_details
            and checkpoint is not None
            and checkpoint.is_unit_done(self.source_name, "stage_a_done")
        )
        if resumed_stage_a and checkpoint is not None:
            matched_seeds = checkpoint.load_pending_candidates(self.source_name)
            self._info(
                f"[startupmap] Resuming from checkpoint — skipping Stage A sitemaps & hubs "
                f"({len(matched_seeds)} pending candidate(s))."
            )
            hub_blocker: list[HumanInterventionRequiredError] = []
        else:
            # Stage A.1 & A.2: Fetch sitemap.xml (and sitemap-jobs.xml concurrently when parallel)
            sitemap_locs: list[str] = []
            lastmod_by_url: dict[str, str] = {}
            extra_sitemap_entries: list[tuple[str, str]] = []

            def _load_main_sitemap() -> list[str]:
                self._info(f"[startupmap] Fetching sitemap index: {config.startupmap_sitemap_url}")
                sm_root = fetch_sitemap_xml(
                    config.startupmap_sitemap_url,
                    fetcher=Fetcher,
                    headers=DEFAULT_BROWSER_HEADERS,
                    timeout_sec=timeout_sec,
                    source_label=self.source_name,
                    network_guard=config.scraper.network_guard,
                )
                return [
                    el.text.strip()
                    for el in sm_root.findall(".//s:loc", SITEMAP_NS)
                    if el.text
                ]

            def _load_jobs_sitemap() -> tuple[dict[str, str], list[tuple[str, str]]]:
                lm_map: dict[str, str] = {}
                extra: list[tuple[str, str]] = []
                try:
                    jobs_sm_root = fetch_sitemap_xml(
                        config.startupmap_jobs_sitemap_url,
                        fetcher=Fetcher,
                        headers=DEFAULT_BROWSER_HEADERS,
                        timeout_sec=timeout_sec,
                        source_label=self.source_name,
                        network_guard=config.scraper.network_guard,
                    )
                    for url_el in jobs_sm_root.findall("s:url", SITEMAP_NS):
                        loc = (url_el.findtext("s:loc", "", SITEMAP_NS) or "").strip()
                        lm = (url_el.findtext("s:lastmod", "", SITEMAP_NS) or "").strip()
                        if not loc:
                            continue
                        canon = canonicalize_url(loc)
                        norm_lm = normalize_iso_date(lm)
                        if norm_lm:
                            lm_map[canon] = norm_lm
                        extra.append((canon, norm_lm))
                    self._info(
                        f"[startupmap] Loaded {len(lm_map)} lastmod timestamp(s) from sitemap-jobs.xml."
                    )
                except HumanInterventionRequiredError:
                    raise
                except Exception as exc:
                    self._info(
                        f"[startupmap] Warning: could not load sitemap-jobs.xml ({exc}); continuing with hub pages."
                    )
                return lm_map, extra

            if config.startupmap_jobs_sitemap_url and config.scraper.concurrency != 1:
                with ThreadPoolExecutor(max_workers=2) as sm_ex:
                    f_main = sm_ex.submit(_load_main_sitemap)
                    f_jobs = sm_ex.submit(_load_jobs_sitemap)
                    sitemap_locs = f_main.result()
                    lastmod_by_url, extra_sitemap_entries = f_jobs.result()
            else:
                sitemap_locs = _load_main_sitemap()
                if config.startupmap_jobs_sitemap_url and not self._is_stopped():
                    lastmod_by_url, extra_sitemap_entries = _load_jobs_sitemap()

            hub_urls = select_startupmap_hub_urls(
                sitemap_locs,
                filters=filters,
                keyword_override=keyword_override,
            )
            if pages_limit > 0:
                hub_urls = hub_urls[:pages_limit]
            self._info(
                f"[startupmap] Selected {len(hub_urls)} hub page(s) from sitemap.xml "
                f"(fetch_details={fetch_details})."
            )

            if self._is_stopped():
                return []

            # Stage A.3: Fetch and parse selected SSR hub pages
            seeds_by_url: dict[str, dict[str, str]] = {}
            seeds_lock = threading.Lock()
            hub_blocker = []

            def _process_hub_html(hub_url: str, html: str) -> None:
                raw_seeds = parse_startupmap_hub_page(html, hub_url=hub_url)
                kept = 0
                for seed in raw_seeds:
                    canon = seed["url"]
                    if not seed["posted_date"] and canon in lastmod_by_url:
                        seed["posted_date"] = lastmod_by_url[canon]
                    with seeds_lock:
                        if canon in seeds_by_url:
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
                    seed["location"] = decision.location or seed["location"]
                    with seeds_lock:
                        seeds_by_url[canon] = seed
                    kept += 1
                self._info(f"[startupmap]   hub {hub_url}: {len(raw_seeds)} links, {kept} matched filters")

            hub_plan = compute_concurrency_plan(
                config.scraper.concurrency,
                source_profile="search_html",
                min_delay_sec=config.scraper.min_delay_sec,
                max_delay_sec=config.scraper.max_delay_sec,
                active_sources=config.scraper.active_sources_count,
                item_count=len(hub_urls),
            )
            hub_workers = hub_plan.max_workers
            if hub_workers <= 1 or len(hub_urls) <= 1:
                with _client_factory("search_html") as http:
                    for hub_url in hub_urls:
                        if self._is_stopped():
                            break
                        try:
                            html = http.get(hub_url)
                        except ScrapingCancelledError:
                            break
                        except HumanInterventionRequiredError as exc:
                            hub_blocker.append(exc)
                            break
                        except Exception as exc:
                            self._info(f"[startupmap] Warning: skipped hub {hub_url} ({exc})")
                            continue
                        _process_hub_html(hub_url, html)
            else:
                hub_stop = threading.Event()
                hub_iter = iter(hub_urls)
                hub_lock = threading.Lock()

                def _hub_worker() -> None:
                    with _client_factory("search_html") as http:
                        while not (self._is_stopped() or hub_stop.is_set()):
                            with hub_lock:
                                if self._is_stopped() or hub_stop.is_set():
                                    return
                                hub_url = next(hub_iter, None)
                            if hub_url is None:
                                return
                            try:
                                html = http.get(hub_url)
                            except ScrapingCancelledError:
                                return
                            except HumanInterventionRequiredError as exc:
                                with hub_lock:
                                    if not hub_blocker:
                                        hub_blocker.append(exc)
                                    hub_stop.set()
                                return
                            except Exception as exc:
                                self._info(f"[startupmap] Warning: skipped hub {hub_url} ({exc})")
                                continue
                            _process_hub_html(hub_url, html)

                with ThreadPoolExecutor(max_workers=hub_workers) as ex:
                    futures = [ex.submit(_hub_worker) for _ in range(hub_workers)]
                    for fut in futures:
                        fut.result()

            # When doing a full scan (pages_limit == 0), also pick up explicitly FR-slugged
            # matches from sitemap-jobs.xml that might not appear on the top-100 SSR hub slices.
            if pages_limit == 0 and extra_sitemap_entries and not self._is_stopped():
                for canon, lm in extra_sitemap_entries:
                    if canon in seeds_by_url:
                        continue
                    candidate = _seed_from_jobs_sitemap_url(canon, lm)
                    if not candidate:
                        continue
                    slug_no_id = _strip_job_id_suffix(canon.rsplit("/job/", 1)[-1])
                    if filters.france_only and has_foreign_marker(slug_no_id, strict_short_codes=False):
                        continue
                    decision = filter_listing_candidate(
                        title=candidate["title"],
                        keyword_text=slug_no_id,
                        company=candidate["company"],
                        location=candidate["location"],
                        extra_location_text=slug_no_id,
                        contract_type=candidate["contract_type"],
                        posted_date=candidate["posted_date"],
                        filters=filters,
                        keyword_override=keyword_override,
                    )
                    if not decision.keep:
                        continue
                    candidate["location"] = decision.location or candidate["location"]
                    seeds_by_url[canon] = candidate

            matched_seeds = list(seeds_by_url.values())
            matched_seeds.sort(key=lambda s: s.get("posted_date") or "", reverse=True)
            self._info(
                f"[startupmap] Pre-filtered {len(matched_seeds)} candidate offer(s) "
                f"(fetch_details={fetch_details})."
            )

        if hub_blocker:
            partial = [
                JobOffer(
                    job_id=s["job_id"],
                    source=self.source_name,
                    title=s["title"],
                    company=s["company"],
                    location=s["location"],
                    contract_type=s["contract_type"],
                    posted_date=s["posted_date"],
                    url=s["url"],
                    description="",
                    language=detect_language(s["title"], default="en"),
                    fetched_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                    content_hash="",
                    status=JobStatus.NEW.value,
                )
                for s in matched_seeds
            ]
            hub_blocker[0].partial_offers = partial
            raise hub_blocker[0]

        if not fetch_details:
            accepted_langs = {l.strip().lower() for l in (filters.languages_accepted or [])}
            collected: list[JobOffer] = []
            for seed in matched_seeds:
                if self._is_stopped() or (jobs_limit and len(collected) >= jobs_limit):
                    break
                lang = detect_language(seed["title"], default="en")
                if accepted_langs and lang not in accepted_langs:
                    continue
                offer = JobOffer(
                    job_id=seed["job_id"],
                    source=self.source_name,
                    title=seed["title"],
                    company=seed["company"],
                    location=seed["location"],
                    contract_type=seed["contract_type"],
                    posted_date=seed["posted_date"],
                    url=seed["url"],
                    description="",
                    language=lang,
                    fetched_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                    content_hash="",
                    status=JobStatus.NEW.value,
                )
                collected.append(offer)
                if self._on_offer is not None:
                    self._on_offer(offer)
            return collected

        if self._is_stopped():
            return []

        # Stage B: Fetch full JobPosting details with incremental skipping & auto AIMD
        candidates = matched_seeds
        if self._known_described_urls or self._cached_skip_urls:
            before_count = len(candidates)
            candidates = [s for s in candidates if not self._should_skip_url(s["url"])]
            skipped_existing = before_count - len(candidates)
            if skipped_existing > 0:
                self._info(
                    f"[startupmap] Skipping {skipped_existing} already-saved/cached offer(s)."
                )

        if not resumed_stage_a and checkpoint is not None:
            checkpoint.save_candidates(
                self.source_name,
                [(canonicalize_url(s["url"]), s) for s in candidates],
            )
            checkpoint.mark_unit_done(self.source_name, "stage_a_done")

        if not candidates:
            return []

        def _process_candidate(
            client: ScraplingHttpClient,
            idx: int,
            total: int,
            seed: dict[str, str],
        ) -> Optional[JobOffer]:
            canon_url = canonicalize_url(seed["url"])
            self._info(
                f"[startupmap] Fetching detail {idx}/{total}: "
                f"{seed['company'] or 'Startup'} — {seed['title']}"
            )
            try:
                det_html = client.get(seed["url"])
            except RuntimeError as exc:
                msg = str(exc)
                if "HTTP 404" in msg or "HTTP 410" in msg:
                    self._info(f"[startupmap]   skipped closed/removed offer ({msg})")
                    self._record_outcome(canon_url, "NOT_FOUND", msg)
                    if checkpoint is not None:
                        checkpoint.mark_candidate(self.source_name, canon_url, "SKIPPED")
                    return None
                raise

            parsed = parse_startupmap_detail_page(det_html, seed["url"], seed=seed)
            desc = parsed["description"]
            lang = detect_language(desc or parsed["title"], default="en")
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
                    self._info(f"[startupmap]   skipped ({detail_decision.reason})")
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
                f"[auto-threads] startupmap: start={detail_plan.initial_workers}, "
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
        self._info(f"[startupmap] Total collected: {len(collected)} full-description France offer(s).")
        return collected
