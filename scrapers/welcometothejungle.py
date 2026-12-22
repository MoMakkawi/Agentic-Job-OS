"""Welcome to the Jungle scraper powered by WTTJ's official public job sitemaps.

Note:
- WTTJ's robots.txt explicitly disallows `*/jobs?query=*` and CloudFront blocks
  automated requests to search/detail HTML pages with HTTP 403 / empty 202.
- WTTJ's robots.txt explicitly publishes `https://www.welcometothejungle.com/sitemaps/index.xml.gz`,
  which lists live canonical offer URLs with `<lastmod>` timestamps and structured slugs.
- Detail-page probing stops cleanly with `HumanInterventionRequiredError` if challenged.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Optional

from scrapling.fetchers import Fetcher

from core.dedup import canonicalize_url
from core.filters import filter_listing_candidate, filters_from_config
from core.geo import (
    fold_accents,
    has_foreign_marker,
    infer_contract_from_text,
    is_explicit_junior_title,
)
from core.models import JobOffer, JobStatus, SearchConfig
from scrapers.base import (
    BaseScraper,
    DEFAULT_BROWSER_HEADERS,
    HumanInterventionRequiredError,
    load_sitemap_entries,
)

_WTTJ_URL_RE = re.compile(
    r"^https?://(?:www\.)?welcometothejungle\.com/(fr|en)/companies/([^/]+)/jobs/([^/?#]+)",
    re.IGNORECASE,
)

_ACRONYMS = {
    "ai": "AI", "it": "IT", "pm": "PM", "pmo": "PMO", "po": "PO",
    "erp": "ERP", "crm": "CRM", "sap": "SAP", "bi": "BI", "sql": "SQL",
    "saas": "SaaS", "b2b": "B2B", "b2c": "B2C", "cdi": "CDI", "cdd": "CDD",
    "vie": "VIE", "via": "VIA", "sas": "SAS", "sa": "SA", "bnp": "BNP",
    "edf": "EDF", "sncf": "SNCF", "lvmh": "LVMH", "ux": "UX", "ui": "UI",
    "qa": "QA", "ml": "ML", "nlp": "NLP", "llm": "LLM", "hr": "HR",
    "rh": "RH", "r&d": "R&D", "api": "API", "devops": "DevOps", "lcnc": "LCNC",
    "si": "SI", "dsi": "DSI",
}
_GENDER_SUFFIX_RE = re.compile(
    r"(?:\b(f-h|h-f|m-f|f-m|m-w-d|w-m-d|m-f-d|f-m-x|h-f-x)\b)$",
    re.IGNORECASE,
)
_FRENCH_JOINERS = {"de", "du", "des", "la", "le", "les", "et", "en", "sur", "sous", "a", "d"}
_PARIS_SUBURBS = {
    "paris", "neuilly-sur-seine", "boulogne-billancourt", "levallois-perret",
    "issy-les-moulineaux", "courbevoie", "puteaux", "clichy", "saint-ouen",
    "saint-ouen-sur-seine", "montrouge", "la-defense", "nanterre", "saint-denis",
    "vincennes", "ivry-sur-seine", "vanves", "malakoff", "gentilly", "suresnes",
    "colombes", "asnieres-sur-seine", "aubervilliers", "pantin", "bobigny",
    "creteil", "guyancourt", "velizy-villacoublay", "massy", "noisiel",
    "saint-cloud", "rueil-malmaison",
}
_LYON_SUBURBS = {
    "lyon", "villeurbanne", "ecully", "venissieux", "caluire-et-cuire",
    "saint-priest", "genas", "dardilly", "limonest", "bron", "vaulx-en-velin",
}


def _humanize_slug(slug: str, keep_gender: bool = False) -> str:
    """Convert a hyphenated URL slug into readable display text with acronym preservation."""
    raw = (slug or "").strip("-_ ")
    if not raw:
        return ""

    gender_suffix = ""
    if keep_gender:
        m = _GENDER_SUFFIX_RE.search(raw)
        if m:
            g = m.group(1).upper().replace("-", "/")
            gender_suffix = f" ({g})"
            raw = raw[: m.start()].rstrip("-_ ")

    words = [w for w in raw.split("-") if w]
    formatted: list[str] = []
    for idx, w in enumerate(words):
        wl = w.lower()
        if wl in _ACRONYMS:
            formatted.append(_ACRONYMS[wl])
        elif idx > 0 and wl in _FRENCH_JOINERS:
            formatted.append(wl)
        else:
            formatted.append(wl.capitalize())
    return " ".join(formatted) + gender_suffix


def _humanize_city(city_slug: str) -> str:
    raw = (city_slug or "").strip("-_ ").lower()
    if not raw:
        return ""
    if raw in ("remote", "teletravail", "full-remote"):
        return "Remote"
    parts = [p for p in raw.split("-") if p]
    out = [
        p if (idx > 0 and p in ("sur", "sous", "les", "la", "le", "en", "et", "de", "du", "des")) else p.capitalize()
        for idx, p in enumerate(parts)
    ]
    if len(out) > 1 and any(p in ("sur", "sous", "les", "en", "et") for p in parts):
        return "-".join(out)
    return " ".join(out)


def _is_likely_city_segment(seg: str) -> bool:
    if not seg:
        return False
    if seg.isupper() and len(seg) <= 8:
        return False
    if any(ch.isdigit() for ch in seg) and len(seg) <= 10:
        return False
    if re.match(r"^[a-z0-9]{7,10}$", seg) and any(ch.isdigit() for ch in seg):
        return False
    return True


def parse_wttj_url(url: str, lastmod: str = "") -> Optional[dict[str, str]]:
    """Parse a Welcome to the Jungle job listing URL and optional sitemap <lastmod>."""
    canon = canonicalize_url(url)
    match = _WTTJ_URL_RE.match(canon)
    if not match:
        return None

    locale = match.group(1).lower()
    company_slug = match.group(2).lower()
    job_part = match.group(3)

    segments = [s for s in job_part.split("_") if s]
    title_slug = segments[0] if segments else job_part
    location_slug = ""
    trailing_id_parts: list[str] = []

    if len(segments) >= 2:
        if _is_likely_city_segment(segments[1]):
            location_slug = segments[1].lower()
            trailing_id_parts = segments[2:]
        else:
            trailing_id_parts = segments[1:]

    job_id = "_".join(trailing_id_parts)[:80] if trailing_id_parts else f"wttj-{company_slug}-{job_part}"[:100]

    posted_date = ""
    if lastmod:
        dm = re.match(r"(\d{4}-\d{2}-\d{2})", lastmod.strip())
        if dm:
            posted_date = dm.group(1)

    return {
        "url": canon,
        "language": locale,
        "company_slug": company_slug,
        "company": _humanize_slug(company_slug),
        "title_slug": title_slug.lower(),
        "title": _humanize_slug(title_slug, keep_gender=True),
        "location_slug": location_slug,
        "location": _humanize_city(location_slug),
        "contract_type": infer_contract_from_text(title_slug),
        "posted_date": posted_date,
        "job_id": job_id,
    }


def _location_match_rank(
    parsed: dict[str, str],
    configured_locations: list[str],
) -> tuple[bool, int]:
    """Return (keep, rank_score) where higher rank_score means a direct city/remote match."""
    if not configured_locations:
        return True, 1

    loc_slug = (parsed.get("location_slug") or "").lower()
    locale = parsed.get("language", "")
    locs_lower = [fold_accents(l.lower()).strip() for l in configured_locations if l.strip()]
    wants_france = "france" in locs_lower
    wants_remote = any(t in locs_lower for t in ("remote", "teletravail"))
    wants_paris = "paris" in locs_lower
    wants_lyon = "lyon" in locs_lower

    if loc_slug:
        for loc in locs_lower:
            if loc in ("france", "remote", "teletravail"):
                continue
            l_slug = re.sub(r"[^a-z0-9]+", "-", loc).strip("-")
            if loc_slug == l_slug or l_slug in loc_slug:
                return True, 3
        if wants_remote and any(tok in loc_slug for tok in ("remote", "teletravail")):
            return True, 3
        if wants_paris and loc_slug in _PARIS_SUBURBS:
            return True, 3
        if wants_lyon and loc_slug in _LYON_SUBURBS:
            return True, 3
        if has_foreign_marker(loc_slug, strict_short_codes=True):
            return False, 0

    if wants_france and locale == "fr":
        return True, 1

    return False, 0


def filter_sitemap_entries(
    raw_entries: list[tuple[str, str]],
    config: SearchConfig,
    keyword_override: Optional[str] = None,
    max_jobs: Optional[int] = None,
) -> list[JobOffer]:
    """Filter parsed sitemap (url, lastmod) pairs using shared JobFilters."""
    filters = filters_from_config(config)
    fetched_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    matched: list[tuple[int, int, str, dict[str, str]]] = []
    seen_urls: set[str] = set()

    for url, lastmod in raw_entries:
        parsed = parse_wttj_url(url, lastmod=lastmod)
        if not parsed or parsed["url"] in seen_urls:
            continue

        decision = filter_listing_candidate(
            title=parsed["title"],
            keyword_text=parsed["title_slug"],
            company=parsed["company"],
            location=parsed["location"],
            extra_location_text=parsed["title_slug"],
            contract_type=parsed["contract_type"],
            posted_date=parsed["posted_date"],
            language=parsed["language"],
            filters=filters,
            keyword_override=keyword_override,
        )
        if not decision.keep:
            continue
        parsed["location"] = decision.location or parsed["location"]

        if filters.france_only:
            _, loc_rank = _location_match_rank(parsed, filters.locations)
            loc_rank = loc_rank or 1
        else:
            keep, loc_rank = _location_match_rank(parsed, filters.locations)
            if not keep:
                continue

        junior_rank = 1 if is_explicit_junior_title(parsed["title"]) else 0
        seen_urls.add(parsed["url"])
        matched.append((junior_rank, loc_rank, parsed["posted_date"], parsed))

    matched.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    if max_jobs and max_jobs > 0:
        matched = matched[:max_jobs]

    return [
        JobOffer(
            job_id=parsed["job_id"],
            source="welcometothejungle",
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
        for _, _, _, parsed in matched
    ]


class WelcomeToTheJungleScraper(BaseScraper):
    """Welcome to the Jungle listing discovery via official robots.txt job sitemaps."""

    source_name = "welcometothejungle"

    def scrape(
        self,
        config: SearchConfig,
        max_pages: Optional[int] = None,
        max_jobs: Optional[int] = None,
        keyword_override: Optional[str] = None,
        listing_only: Optional[bool] = None,
    ) -> list[JobOffer]:
        raw_pages = config.scraper.max_pages if max_pages is None else max_pages
        max_shards = raw_pages if (raw_pages and raw_pages > 0) else 0
        raw_jobs = config.scraper.max_jobs_per_run if max_jobs is None else max_jobs
        jobs_limit = raw_jobs if (raw_jobs and raw_jobs > 0) else 0
        use_listing_only = config.scraper.listing_only if listing_only is None else listing_only
        timeout_sec = max(15.0, config.scraper.timeout_ms / 1000.0)

        raw_entries, partial_error = load_sitemap_entries(
            config.wttj_sitemap_url,
            fetcher=Fetcher,
            shard_filter="job-listings",
            source_label="wttj",
            timeout_sec=timeout_sec,
            max_shards=max_shards,
            min_delay_sec=config.scraper.min_delay_sec,
            max_delay_sec=config.scraper.max_delay_sec,
            headers=DEFAULT_BROWSER_HEADERS,
            reject_empty_202=True,
            delay_fn=self.polite_delay,
            log_fn=self._info,
        )

        offers = filter_sitemap_entries(
            raw_entries,
            config=config,
            keyword_override=keyword_override,
            max_jobs=jobs_limit,
        )
        self._info(
            f"[wttj] Matched {len(offers)} entry-level France offer(s) from {len(raw_entries)} sitemap entries "
            f"(listing_only={use_listing_only})."
        )
        if partial_error is not None:
            partial_error.partial_offers = offers
            raise partial_error

        if not use_listing_only and offers:
            self._info(
                "[wttj] Checking detail pages (note: WTTJ detail pages are CloudFront/WAF-protected "
                "for automated clients and will pause cleanly if challenged)."
            )
            probe_url = offers[0].url
            resp = Fetcher.get(
                probe_url,
                headers=DEFAULT_BROWSER_HEADERS,
                stealthy_headers=False,
                timeout=timeout_sec,
            )
            if resp.status in (403, 429, 503) or (resp.status == 202 and not resp.body):
                raise HumanInterventionRequiredError(
                    reason=(
                        f"WTTJ detail page returned HTTP {resp.status} (CloudFront/WAF gate). "
                        "Keep default sitemap listing-only mode."
                    ),
                    url=probe_url,
                    partial_offers=offers,
                )

        return offers
