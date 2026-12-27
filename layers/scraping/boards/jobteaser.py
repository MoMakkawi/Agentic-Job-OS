"""JobTeaser scraper powered by Scrapling (Fetcher, FetcherSession, and Selector).

Discovers matching entry-level France offers through JobTeaser's official robots.txt
sitemap index (`assets-cf.jobteaser.com/sitemaps/sitemap.xml`) using shared sitemap
helpers, then fetches each individual offer detail page using `ScraplingHttpClient`
+ `Selector` with polite delays, retries, incremental resume-skipping, and strict
detection-only anti-bot safety.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional

from scrapling.fetchers import Fetcher, FetcherSession
from scrapling.parser import Selector

from layers.scraping.utils.concurrency import (
    AdaptiveConcurrencyController,
    compute_concurrency_plan,
)
from layers.scraping.utils.dedup import canonicalize_url, compute_content_hash, detect_language
from layers.scraping.utils.extractor import extract_offer_metadata
from layers.cleaning.filters import (
    filter_detailed_offer,
    filter_listing_candidate,
    filters_from_config,
)
from layers.scraping.utils.geo import (
    extract_french_location,
    fold_and_slugify,
    has_foreign_marker,
    infer_contract_from_text,
    is_explicit_junior_title,
)
from shared.models import JobOffer, JobStatus, SearchConfig
from layers.scraping.base import (
    BaseScraper,
    DEFAULT_BROWSER_HEADERS,
    HumanInterventionRequiredError,
    ScraplingHttpClient,
    find_job_posting_jsonld,
    format_jsonld_location,
    html_to_clean_text,
    load_sitemap_entries,
    node_text,
    normalize_iso_date,
    run_parallel_detail_fetch,
)

_JT_SITEMAP_URL_RE = re.compile(
    r"^https?://(?:www\.)?jobteaser\.com/(fr|en)/job-offers/"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:-(.+))?$",
    re.IGNORECASE,
)
_JT_EMPLOYMENT_TYPE_MAP = {
    "CDI": "CDI",
    "PERMANENT": "CDI",
    "PERMANENT CONTRACT": "CDI",
    "FULL TIME POSITION": "CDI",
    "FULL-TIME POSITION": "CDI",
    "CDD": "CDD",
    "TEMPORARY": "CDD",
    "FIXED_TERM": "CDD",
    "FIXED-TERM": "CDD",
    "FIXED TERM": "CDD",
    "FIXED-TERM CONTRACT": "CDD",
    "FIXED TERM CONTRACT": "CDD",
    "STAGE": "Stage",
    "INTERN": "Stage",
    "INTERNSHIP": "Stage",
    "ALTERNANCE": "Alternance",
    "APPRENTICE": "Alternance",
    "APPRENTICESHIP": "Alternance",
    "VIE": "VIE",
    "VIA": "VIE",
    "V.I.E": "VIE",
    "V.I.E.": "VIE",
    "V.I.A": "VIE",
    "V.I.A.": "VIE",
    "GRADUATE PROGRAM": "Graduate Program",
    "GRADUATE PROGRAMME": "Graduate Program",
    "STUDENT JOB": "Student Job",
    "WORKING STUDENT": "Student Job",
    "FREELANCE": "Freelance",
    "CONTRACTOR": "Freelance",
}


def _humanize_jt_slug(slug: str) -> str:
    acronyms = {
        "ai": "AI", "it": "IT", "pm": "PM", "pmo": "PMO", "po": "PO",
        "erp": "ERP", "crm": "CRM", "sap": "SAP", "bi": "BI", "sql": "SQL",
        "cdi": "CDI", "cdd": "CDD", "vie": "VIE", "via": "VIA", "saas": "SaaS",
        "hr": "HR", "rh": "RH", "dsi": "DSI", "si": "SI", "ux": "UX", "ui": "UI",
        "ia": "IA", "data": "Data",
    }
    joiners = {"de", "du", "des", "la", "le", "les", "et", "en", "sur", "sous", "a", "d"}
    raw = re.sub(
        r"(?:-(?:h-f|f-h|h-f-x|f-h-x|m-f|f-m|m-f-x))+$",
        "",
        slug or "",
        flags=re.IGNORECASE,
    )
    words = [w for w in raw.split("-") if w]
    out: list[str] = []
    for idx, w in enumerate(words):
        wl = w.lower()
        if wl in acronyms:
            out.append(acronyms[wl])
        elif idx > 0 and wl in joiners:
            out.append(wl)
        else:
            out.append(wl.capitalize())
    return " ".join(out).strip()


def _normalize_jt_employment_type(raw: Any) -> str:
    """Map explicit JobPosting employmentType values; ignores generic 'FULL_TIME'."""
    if not raw:
        return ""
    values = raw if isinstance(raw, list) else [raw]
    for item in values:
        token = str(item or "").strip().upper()
        if not token or token in ("FULL_TIME", "FULL-TIME", "FULL TIME", "PART_TIME", "PART-TIME"):
            continue
        if token in _JT_EMPLOYMENT_TYPE_MAP:
            return _JT_EMPLOYMENT_TYPE_MAP[token]
        inferred = infer_contract_from_text(token)
        if inferred:
            return inferred
    return ""


def _extract_jt_header_contract(doc: Selector) -> str:
    """Extract contract type from JobTeaser's detail view header badges."""
    for sel in (
        '[data-testid="jobad-DetailView__CandidacyDetails__contract"]',
        '[data-testid="jobad-DetailView__CandidacyDetails__Contract"]',
    ):
        for node in doc.css(sel):
            raw = node_text(node)
            if not raw:
                continue
            token = raw.strip().upper()
            if token in _JT_EMPLOYMENT_TYPE_MAP:
                return _JT_EMPLOYMENT_TYPE_MAP[token]
            inferred = infer_contract_from_text(raw)
            if inferred:
                return inferred
    return ""


def parse_jobteaser_detail_page(
    html: str,
    url: str,
    seed: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """Parse a JobTeaser offer detail page into structured fields and extracted metadata."""
    seed = seed or {}
    canon_url = canonicalize_url(url)
    doc = Selector(html or "")
    jp = find_job_posting_jsonld(doc)

    url_match = _JT_SITEMAP_URL_RE.match(canon_url)
    job_id = str(seed.get("job_id") or (url_match.group(2).lower() if url_match else "")).strip()
    title = str(seed.get("title") or "").strip()
    company = str(seed.get("company") or "").strip()
    location = str(seed.get("location") or "").strip()
    address_country = ""
    contract_type = str(seed.get("contract_type") or "").strip()
    posted_date = str(seed.get("posted_date") or "").strip()
    description_parts: list[str] = []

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

        jp_contract = _normalize_jt_employment_type(jp.get("employmentType"))
        if jp_contract:
            contract_type = jp_contract

        jp_date = normalize_iso_date(jp.get("datePosted"))
        if jp_date:
            posted_date = jp_date

        if jp.get("description"):
            desc_text = html_to_clean_text(str(jp["description"]))
            if desc_text:
                description_parts.append(desc_text)
        for field_key, heading in (
            ("responsibilities", "Missions"),
            ("qualifications", "Profil recherché"),
        ):
            val = jp.get(field_key)
            if val:
                part_text = html_to_clean_text(str(val))
                if part_text and part_text not in "\n".join(description_parts):
                    description_parts.append(f"{heading}\n{part_text}")
        if jp.get("skills"):
            skills_raw = jp["skills"]
            skills_text = (
                ", ".join(str(s).strip() for s in skills_raw if str(s).strip())
                if isinstance(skills_raw, list)
                else html_to_clean_text(str(skills_raw))
            )
            if skills_text and skills_text.lower() not in "\n".join(description_parts).lower():
                description_parts.append(f"Compétences\n{skills_text}")

    # Clean Selector HTML fallbacks when JSON-LD is missing or partial.
    if not (jp and jp.get("title")):
        for sel in ('[data-testid="jobad-DetailView__Heading__title"]', "h1"):
            nodes = doc.css(sel)
            if nodes:
                txt = node_text(nodes[0])
                if txt:
                    title = txt
                    break
        else:
            og_title = doc.css('meta[property="og:title"]')
            if og_title:
                og_val = str((og_title[0].attrib or {}).get("content") or "").strip()
                if og_val:
                    title = og_val

    if not company:
        for sel in (
            '[data-testid="jobad-DetailView__Heading__company_name"]',
            '[data-testid*="company-name"]',
            '[data-testid*="company"]',
            'a[href*="/companies/"]',
        ):
            for node in doc.css(sel):
                txt = node_text(node)
                if txt and len(txt) <= 100:
                    company = txt
                    break
            if company:
                break

    if not location:
        loc_nodes = doc.css('[data-testid="jobad-DetailView__CandidacyDetails__Locations"]')
        if loc_nodes:
            loc_txt = node_text(loc_nodes[0])
            if loc_txt:
                location = loc_txt

    if not posted_date:
        time_nodes = doc.css("time[datetime]")
        if time_nodes:
            dt_val = normalize_iso_date((time_nodes[0].attrib or {}).get("datetime"))
            if dt_val:
                posted_date = dt_val

    # Prefer JobTeaser's explicit header contract badge over generic JSON-LD FULL_TIME.
    header_contract = _extract_jt_header_contract(doc)
    if header_contract:
        contract_type = header_contract
    elif not contract_type and title:
        contract_type = infer_contract_from_text(title)

    full_description = "\n\n".join(p for p in description_parts if p).strip()
    if not full_description:
        for sel in (
            '[data-testid="jobad-DetailView__Description"]',
            '[data-testid*="description"]',
            "article",
            "main",
            "body",
        ):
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
                candidate = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
                if candidate:
                    full_description = candidate
                    break
        if not full_description:
            full_description = html_to_clean_text(html)

    sanitized_jsonld = jp
    if (
        isinstance(jp, dict)
        and str(jp.get("experienceRequirements") or "").strip().lower() == "no requirements"
    ):
        sanitized_jsonld = {k: v for k, v in jp.items() if k != "experienceRequirements"}

    extracted = extract_offer_metadata(
        description=full_description,
        title=title,
        html=html,
        source="jobteaser",
        jsonld=sanitized_jsonld,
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
        "description": full_description,
        **extracted,
    }


def parse_jobteaser_sitemap_url(url: str, lastmod: str = "") -> Optional[dict[str, str]]:
    """Parse a JobTeaser sitemap URL into structured metadata."""
    canon = canonicalize_url(url)
    m = _JT_SITEMAP_URL_RE.match(canon)
    if not m:
        return None
    locale = m.group(1).lower()
    job_id = m.group(2).lower()
    slug = (m.group(3) or "").strip("- ").lower()
    return {
        "url": canon,
        "job_id": job_id,
        "language": locale,
        "slug": slug,
        "title": _humanize_jt_slug(slug),
        "company": "",
        "location": extract_french_location(slug),
        "contract_type": infer_contract_from_text(slug),
        "posted_date": normalize_iso_date(lastmod),
    }


def _preserve_city_over_region(raw_location: str, filtered_location: str) -> str:
    """Keep the city name when `extract_french_location` picks a multi-word region over it."""
    raw = (raw_location or "").strip()
    filtered = (filtered_location or "").strip()
    if "," in raw:
        city, rest = [p.strip() for p in raw.split(",", 1)]
        if city and (
            not filtered
            or filtered.lower() == "france"
            or fold_and_slugify(filtered) == fold_and_slugify(rest)
        ):
            return city
    return filtered or raw


def filter_jobteaser_sitemap_entries(
    raw_entries: list[tuple[str, str]],
    config: SearchConfig,
    keyword_override: Optional[str] = None,
    max_jobs: Optional[int] = None,
) -> list[JobOffer]:
    """Filter JobTeaser sitemap (url, lastmod) entries using shared JobFilters."""
    filters = filters_from_config(config)
    fetched_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    matched: list[tuple[int, int, int, str, dict[str, str]]] = []
    seen_urls: set[str] = set()

    for url, lastmod in raw_entries:
        parsed = parse_jobteaser_sitemap_url(url, lastmod=lastmod)
        if not parsed or parsed["url"] in seen_urls or not parsed["slug"]:
            continue

        defer_geo_to_detail = bool(
            filters.france_only
            and parsed["language"] in ("fr", "en")
            and not parsed["location"]
            and not has_foreign_marker(parsed["slug"], strict_short_codes=False)
        )
        extra_loc = f"{parsed['slug']} france" if defer_geo_to_detail else parsed["slug"]

        decision = filter_listing_candidate(
            title=parsed["slug"],
            keyword_text=parsed["slug"],
            location=parsed["location"],
            extra_location_text=extra_loc,
            contract_type=parsed["contract_type"],
            posted_date=parsed["posted_date"],
            language=parsed["language"],
            filters=filters,
            keyword_override=keyword_override,
        )
        if not decision.keep:
            continue
        if not defer_geo_to_detail:
            parsed["location"] = decision.location or parsed["location"]

        seen_urls.add(parsed["url"])
        has_explicit_loc = 1 if parsed["location"] else 0
        is_fr_locale = 1 if parsed["language"] == "fr" else 0
        junior_rank = 1 if is_explicit_junior_title(parsed["slug"]) else 0
        matched.append((has_explicit_loc, is_fr_locale, junior_rank, parsed["posted_date"], parsed))

    matched.sort(key=lambda item: (item[0], item[1], item[2], item[3]), reverse=True)
    if max_jobs and max_jobs > 0:
        matched = matched[:max_jobs]

    return [
        JobOffer(
            job_id=parsed["job_id"],
            source="jobteaser",
            title=parsed["title"],
            company=parsed["company"],
            location=parsed["location"],
            contract_type=parsed["contract_type"],
            posted_date=parsed["posted_date"],
            url=parsed["url"],
            description="",
            language=parsed["language"],
            fetched_at=fetched_at,
            content_hash="",
            status=JobStatus.NEW.value,
        )
        for _, _, _, _, parsed in matched
    ]


class JobTeaserScraper(BaseScraper):
    """JobTeaser sitemap discovery + detail-page scraper powered by Scrapling."""

    source_name = "jobteaser"

    def scrape(
        self,
        config: SearchConfig,
        max_pages: Optional[int] = None,
        max_jobs: Optional[int] = None,
        keyword_override: Optional[str] = None,
    ) -> list[JobOffer]:
        raw_pages = config.scraper.max_pages if max_pages is None else max_pages
        max_shards = raw_pages if (raw_pages and raw_pages > 0) else 0
        raw_jobs = config.scraper.max_jobs_per_run if max_jobs is None else max_jobs
        jobs_limit = raw_jobs if (raw_jobs and raw_jobs > 0) else 0
        timeout_sec = max(15.0, config.scraper.timeout_ms / 1000.0)

        filters = filters_from_config(config)
        checkpoint = self._checkpoint

        def _serialize_jt_seed(o: JobOffer) -> dict[str, str]:
            return {
                "job_id": o.job_id,
                "title": o.title,
                "company": o.company,
                "location": o.location,
                "contract_type": o.contract_type,
                "posted_date": o.posted_date,
                "url": o.url,
                "language": o.language,
                "fetched_at": o.fetched_at,
            }

        def _deserialize_jt_seed(d: dict[str, Any]) -> JobOffer:
            return JobOffer(
                job_id=str(d.get("job_id") or ""),
                source=self.source_name,
                title=str(d.get("title") or ""),
                company=str(d.get("company") or ""),
                location=str(d.get("location") or ""),
                contract_type=str(d.get("contract_type") or ""),
                posted_date=str(d.get("posted_date") or ""),
                url=str(d.get("url") or ""),
                description="",
                language=str(d.get("language") or "fr"),
                fetched_at=str(d.get("fetched_at") or datetime.now(timezone.utc).replace(microsecond=0).isoformat()),
                content_hash="",
                status=JobStatus.NEW.value,
            )

        resumed_stage_a = bool(
            checkpoint is not None
            and checkpoint.is_unit_done(self.source_name, "stage_a_done")
        )
        if resumed_stage_a and checkpoint is not None:
            raw_pending = checkpoint.load_pending_candidates(self.source_name)
            candidates = [_deserialize_jt_seed(d) for d in raw_pending if d.get("url")]
            self._info(
                f"[jobteaser] Resuming from checkpoint — skipping Stage A sitemaps "
                f"({len(candidates)} pending candidate(s))."
            )
        else:
            raw_entries, partial_error = load_sitemap_entries(
                config.jobteaser_sitemap_url,
                fetcher=Fetcher,
                shard_filter="job_ads_sitemap",
                source_label=self.source_name,
                timeout_sec=timeout_sec,
                max_shards=max_shards,
                min_delay_sec=config.scraper.min_delay_sec,
                max_delay_sec=config.scraper.max_delay_sec,
                headers=DEFAULT_BROWSER_HEADERS,
                concurrency=config.scraper.concurrency,
                active_sources=config.scraper.active_sources_count,
                delay_fn=self.polite_delay,
                log_fn=self._info,
                stop_event=self._stop_event,
                rate_limiter=config.scraper.rate_limiter,
                network_guard=config.scraper.network_guard,
            )
            offers = filter_jobteaser_sitemap_entries(
                raw_entries,
                config=config,
                keyword_override=keyword_override,
                max_jobs=0,
            )
            self._info(
                f"[jobteaser] Matched {len(offers)} entry-level France offer(s) "
                f"from {len(raw_entries)} sitemap entries."
            )
            if partial_error is not None:
                partial_error.partial_offers = offers
                raise partial_error

            if self._is_stopped() or not offers:
                return []

            candidates = offers

        if self._known_described_urls or self._cached_skip_urls:
            before_count = len(candidates)
            candidates = [o for o in candidates if not self._should_skip_url(o.url)]
            skipped_existing = before_count - len(candidates)
            if skipped_existing > 0:
                self._info(
                    f"[jobteaser] Skipping {skipped_existing} already-saved/cached offer(s)."
                )

        if not resumed_stage_a and checkpoint is not None:
            checkpoint.save_candidates(
                self.source_name,
                [(canonicalize_url(o.url), _serialize_jt_seed(o)) for o in candidates],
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
            seed_offer: JobOffer,
        ) -> Optional[JobOffer]:
            canon_url = canonicalize_url(seed_offer.url)
            if self._should_skip_url(canon_url):
                return None
            self._info(f"[jobteaser] Fetching detail {idx}/{total}: {seed_offer.title}")
            try:
                det_html = client.get(seed_offer.url)
            except RuntimeError as exc:
                msg = str(exc)
                if "HTTP 404" in msg or "HTTP 410" in msg:
                    self._record_outcome(canon_url, "NOT_FOUND", msg)
                    if checkpoint is not None:
                        checkpoint.mark_candidate(self.source_name, canon_url, "SKIPPED")
                    return None
                raise
            parsed = parse_jobteaser_detail_page(
                det_html,
                seed_offer.url,
                seed={
                    "job_id": seed_offer.job_id,
                    "title": seed_offer.title,
                    "company": seed_offer.company,
                    "location": seed_offer.location,
                    "contract_type": seed_offer.contract_type,
                    "posted_date": seed_offer.posted_date,
                },
            )
            desc = parsed["description"]
            lang = detect_language(desc or parsed["title"], default=seed_offer.language or "fr")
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
                if "experience" in detail_decision.reason:
                    self._info(f"[jobteaser]   skipped ({detail_decision.reason})")
                self._record_outcome(canon_url, "FILTERED", detail_decision.reason)
                if checkpoint is not None:
                    checkpoint.mark_candidate(self.source_name, canon_url, "SKIPPED")
                return None
            parsed["location"] = _preserve_city_over_region(
                parsed["location"], detail_decision.location
            )

            if checkpoint is not None:
                checkpoint.mark_candidate(self.source_name, canon_url, "DONE")

            return JobOffer(
                job_id=parsed["job_id"],
                source=self.source_name,
                title=parsed["title"],
                company=parsed["company"],
                location=parsed["location"],
                contract_type=parsed["contract_type"] or infer_contract_from_text(parsed["title"]),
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
                f"[auto-threads] jobteaser: start={detail_plan.initial_workers}, "
                f"max={detail_plan.max_workers} ({detail_plan.reason})"
            )
        controller = AdaptiveConcurrencyController(
            detail_plan,
            log_fn=self._info,
            source_label=self.source_name,
        )

        return run_parallel_detail_fetch(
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
