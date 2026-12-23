"""Welcome to the Jungle scraper powered by official sitemaps and public JSON API.

Discovers matching entry-level France offers through WTTJ's official robots.txt
sitemap (`https://www.welcometothejungle.com/sitemaps/index.xml.gz`), then fetches
each individual offer's full description and structured metadata from WTTJ's
un-gated public JSON API (`api.welcometothejungle.com/api/v1/organizations/<org>/jobs/<slug>`)
using `ScraplingHttpClient` with polite delays, retries, incremental resume-skipping,
and strict detection-only anti-bot safety.

Note:
- WTTJ's robots.txt explicitly disallows `*/jobs?query=*` and CloudFront blocks/times out
  automated requests to HTML job pages on `www.welcometothejungle.com`.
- Using the official sitemap for discovery + public JSON API for details avoids HTML
  WAF gates cleanly without bypassing any anti-bot challenge.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional

from scrapling.fetchers import Fetcher, FetcherSession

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
    DEFAULT_JSON_HEADERS,
    HumanInterventionRequiredError,
    ScraplingHttpClient,
    html_to_clean_text,
    load_sitemap_entries,
    normalize_iso_date,
    run_parallel_detail_fetch,
)

WTTJ_API_BASE_URL = "https://api.welcometothejungle.com/api/v1"

_WTTJ_CONTRACT_MAP = {
    "FULL_TIME": "CDI",
    "PERMANENT": "CDI",
    "CDI": "CDI",
    "TEMPORARY": "CDD",
    "FIXED_TERM": "CDD",
    "FIXED-TERM": "CDD",
    "FIXED TERM": "CDD",
    "CDD": "CDD",
    "INTERNSHIP": "Stage",
    "INTERN": "Stage",
    "STAGE": "Stage",
    "APPRENTICESHIP": "Alternance",
    "WORK_STUDY": "Alternance",
    "ALTERNANCE": "Alternance",
    "VIE": "VIE",
    "VIA": "VIE",
    "FREELANCE": "Freelance",
    "CONTRACTOR": "Freelance",
}

_WTTJ_SAME_HOST_DOMAINS = ("welcometothejungle.com", "welcomekit.co")

_WTTJ_EXP_ZERO_OR_LT1 = {
    "NO_EXPERIENCE",
    "LESS_THAN_6_MONTHS",
    "LESS_THAN_1_YEAR",
    "6_MONTHS_TO_1_YEAR",
    "0_TO_1_YEAR",
    "0_TO_1_YEARS",
}
_WTTJ_EXP_RANGE_RE = re.compile(r"^(\d+)_TO_(\d+)_YEARS?$")
_WTTJ_EXP_MIN_RE = re.compile(r"^(?:MORE|GREATER)_THAN_(\d+)_YEARS?$|^(\d+)_PLUS_YEARS?$")
_WTTJ_EXP_LT_RE = re.compile(r"^LESS_THAN_(\d+)_YEARS?$")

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


def build_wttj_api_url(url: str) -> Optional[str]:
    """Build the WTTJ public JSON API URL while preserving exact slug casing."""
    canon = canonicalize_url(url)
    match = _WTTJ_URL_RE.match(canon)
    if not match:
        return None
    company_slug = match.group(2)
    job_slug = match.group(3)
    return f"{WTTJ_API_BASE_URL}/organizations/{company_slug}/jobs/{job_slug}"


def _normalize_wttj_contract_type(raw: Any) -> str:
    """Map explicit WTTJ API contract_type values; ignores generic PART_TIME/OTHER."""
    token = str(raw or "").strip().upper()
    if not token or token in ("PART_TIME", "PART-TIME", "PART TIME", "OTHER"):
        return ""
    if token in _WTTJ_CONTRACT_MAP:
        return _WTTJ_CONTRACT_MAP[token]
    return infer_contract_from_text(token)


def _format_wttj_experience_level(raw: Any) -> str:
    """Convert WTTJ experience_level enums into extractor/filter-compatible hints."""
    token = str(raw or "").strip().upper()
    if not token:
        return ""
    if token in _WTTJ_EXP_ZERO_OR_LT1:
        return "moins d'1 an"
    m = _WTTJ_EXP_RANGE_RE.match(token)
    if m:
        return f"{int(m.group(1))}-{int(m.group(2))} years"
    m = _WTTJ_EXP_MIN_RE.match(token)
    if m:
        n = int(m.group(1) or m.group(2))
        return f"{n}+ years"
    m = _WTTJ_EXP_LT_RE.match(token)
    if m:
        n = int(m.group(1))
        return "moins d'1 an" if n <= 1 else f"0-{n} years"
    return ""


def _extract_wttj_location(job: dict[str, Any]) -> tuple[str, str]:
    """Return (formatted_location, address_country) preferring French offices."""
    candidates: list[dict[str, Any]] = []
    primary = job.get("office")
    if isinstance(primary, dict):
        candidates.append(primary)
    for item in job.get("offices") or []:
        if isinstance(item, dict) and item not in candidates:
            candidates.append(item)

    if not candidates:
        return "", ""

    chosen = next(
        (
            o
            for o in candidates
            if str(o.get("country_code") or "").strip().upper() == "FR"
        ),
        candidates[0],
    )
    country_code = str(chosen.get("country_code") or "").strip().upper()
    city = str(chosen.get("city") or chosen.get("local_city") or "").strip()
    zip_code = str(chosen.get("zip_code") or "").strip()
    district = str(chosen.get("district") or chosen.get("local_district") or "").strip()
    address = str(chosen.get("address") or chosen.get("local_address") or "").strip()

    if city and zip_code and len(zip_code) >= 2 and zip_code[:2].isdigit() and country_code == "FR":
        return f"{city} - {zip_code[:2]}", country_code
    if city:
        return city, country_code
    if district:
        return district, country_code
    if address:
        return address, country_code
    if country_code == "FR":
        return "France", country_code
    return "", country_code


def _extract_wttj_direct_apply(apply_url: Any) -> bool:
    """Return True when applications stay on WTTJ/WelcomeKit rather than an external ATS."""
    raw = str(apply_url or "").strip().lower()
    if not raw:
        return True
    return any(domain in raw for domain in _WTTJ_SAME_HOST_DOMAINS)


def _extract_wttj_skills_and_tools(job: dict[str, Any], lang: str) -> str:
    """Extract localized skill and tool names, deduplicated in order."""
    preferred_langs = [l for l in (lang, "fr", "en") if l]
    items: list[str] = []
    seen: set[str] = set()

    for skill in job.get("skills") or []:
        if not isinstance(skill, dict):
            name = str(skill or "").strip()
        else:
            raw_name = skill.get("name")
            if isinstance(raw_name, dict):
                name = ""
                for key in preferred_langs:
                    val = str(raw_name.get(key) or "").strip()
                    if val:
                        name = val
                        break
                if not name:
                    for val in raw_name.values():
                        s = str(val or "").strip()
                        if s:
                            name = s
                            break
            else:
                name = str(raw_name or "").strip()
        norm = name.lower()
        if name and norm not in seen:
            seen.add(norm)
            items.append(name)

    for tool in job.get("tools") or []:
        name = str(tool.get("name") if isinstance(tool, dict) else tool or "").strip()
        norm = name.lower()
        if name and norm not in seen:
            seen.add(norm)
            items.append(name)

    return ", ".join(items)


def parse_wttj_detail_payload(
    payload: dict[str, Any],
    url: str,
    seed: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """Parse a WTTJ public API job JSON payload into structured fields and metadata."""
    seed = seed or {}
    canon_url = canonicalize_url(url)
    job = (
        payload.get("job")
        if isinstance(payload, dict) and isinstance(payload.get("job"), dict)
        else (payload if isinstance(payload, dict) else {})
    )

    raw_status = str(job.get("status") or "").strip().lower()
    is_active = (
        (not raw_status or raw_status in ("published", "open", "active"))
        and not job.get("archived_at")
    )

    title = str(job.get("name") or seed.get("title") or "").strip()
    org = job.get("organization")
    if isinstance(org, dict) and org.get("name"):
        company = str(org["name"]).strip()
    elif isinstance(org, str) and org.strip():
        company = org.strip()
    else:
        company = str(seed.get("company") or "").strip()

    job_id = str(
        seed.get("job_id")
        or job.get("reference")
        or job.get("wttj_reference")
        or ""
    ).strip()

    api_loc, address_country = _extract_wttj_location(job)
    location = api_loc or str(seed.get("location") or "").strip()

    contract_type = (
        _normalize_wttj_contract_type(job.get("contract_type"))
        or str(seed.get("contract_type") or "").strip()
        or infer_contract_from_text(title)
    )

    posted_date = (
        normalize_iso_date(job.get("published_at") or job.get("updated_at"))
        or str(seed.get("posted_date") or "").strip()
    )
    api_language = str(job.get("language") or "").strip().lower()
    is_en = api_language == "en"

    parts: list[str] = []
    summary_text = html_to_clean_text(str(job.get("summary") or ""), unescape=True)
    if summary_text:
        parts.append(summary_text)

    desc_text = html_to_clean_text(str(job.get("description") or ""), unescape=True)
    if desc_text:
        parts.append(desc_text)

    raw_missions = job.get("key_missions")
    if isinstance(raw_missions, list):
        mission_lines = [
            f"- {txt}"
            for item in raw_missions
            if (txt := html_to_clean_text(str(item or ""), unescape=True))
        ]
        if mission_lines:
            heading = "Key missions" if is_en else "Missions principales"
            parts.append(f"{heading}\n" + "\n".join(mission_lines))

    joined_so_far = "\n\n".join(parts)
    profile_text = html_to_clean_text(str(job.get("profile") or ""), unescape=True)
    if profile_text and profile_text not in joined_so_far:
        heading = "Preferred experience" if is_en else "Profil recherché"
        parts.append(f"{heading}\n{profile_text}")

    joined_so_far = "\n\n".join(parts)
    process_text = html_to_clean_text(str(job.get("recruitment_process") or ""), unescape=True)
    if process_text and process_text not in joined_so_far:
        heading = "Recruitment process" if is_en else "Processus de recrutement"
        parts.append(f"{heading}\n{process_text}")

    skills_text = _extract_wttj_skills_and_tools(job, api_language or str(seed.get("language") or "fr"))
    joined_so_far = "\n\n".join(parts)
    if skills_text and skills_text.lower() not in joined_so_far.lower():
        heading = "Skills" if is_en else "Compétences"
        parts.append(f"{heading}\n{skills_text}")

    full_description = "\n\n".join(p for p in parts if p).strip()
    if not full_description:
        for fallback_key in ("company_description", "company_summary"):
            fb_text = html_to_clean_text(str(job.get(fallback_key) or ""), unescape=True)
            if fb_text:
                full_description = fb_text
                break

    experience_hint = _format_wttj_experience_level(job.get("experience_level"))
    direct_apply = _extract_wttj_direct_apply(job.get("apply_url"))

    extracted = extract_offer_metadata(
        description=full_description,
        title=title,
        html="",
        source="welcometothejungle",
        jsonld={"directApply": direct_apply},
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
        "description": full_description,
        "language": api_language,
        "experience_hint": experience_hint,
        "is_active": is_active,
        **extracted,
    }


class WelcomeToTheJungleScraper(BaseScraper):
    """Welcome to the Jungle sitemap discovery + public JSON API detail scraper."""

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
        fetch_details = (
            (not listing_only)
            if listing_only is not None
            else bool(config.wttj_fetch_details)
        )
        timeout_sec = max(15.0, config.scraper.timeout_ms / 1000.0)

        filters = filters_from_config(config)
        checkpoint = self._checkpoint

        def _serialize_wttj_seed(o: JobOffer) -> dict[str, str]:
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

        def _deserialize_wttj_seed(d: dict[str, Any]) -> JobOffer:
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
            fetch_details
            and checkpoint is not None
            and checkpoint.is_unit_done(self.source_name, "stage_a_done")
        )
        if resumed_stage_a and checkpoint is not None:
            raw_pending = checkpoint.load_pending_candidates(self.source_name)
            candidates = [_deserialize_wttj_seed(d) for d in raw_pending if d.get("url")]
            self._info(
                f"[wttj] Resuming from checkpoint — skipping Stage A sitemaps "
                f"({len(candidates)} pending candidate(s))."
            )
        else:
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
                concurrency=config.scraper.concurrency,
                active_sources=config.scraper.active_sources_count,
                delay_fn=self.polite_delay,
                log_fn=self._info,
                stop_event=self._stop_event,
                rate_limiter=config.scraper.rate_limiter,
                network_guard=config.scraper.network_guard,
            )

            offers = filter_sitemap_entries(
                raw_entries,
                config=config,
                keyword_override=keyword_override,
                max_jobs=0 if fetch_details else jobs_limit,
            )
            self._info(
                f"[wttj] Matched {len(offers)} entry-level France offer(s) "
                f"from {len(raw_entries)} sitemap entries (fetch_details={fetch_details})."
            )
            if partial_error is not None:
                partial_error.partial_offers = offers
                raise partial_error

            if self._is_stopped():
                return [] if fetch_details else offers

            if not fetch_details or not offers:
                return offers

            candidates = offers

        if self._known_described_urls or self._cached_skip_urls:
            before_count = len(candidates)
            candidates = [o for o in candidates if not self._should_skip_url(o.url)]
            skipped_existing = before_count - len(candidates)
            if skipped_existing > 0:
                self._info(
                    f"[wttj] Skipping {skipped_existing} already-saved/cached offer(s)."
                )

        if not resumed_stage_a and checkpoint is not None:
            checkpoint.save_candidates(
                self.source_name,
                [(canonicalize_url(o.url), _serialize_wttj_seed(o)) for o in candidates],
            )
            checkpoint.mark_unit_done(self.source_name, "stage_a_done")

        if not candidates:
            return []

        def _client_factory() -> ScraplingHttpClient:
            return ScraplingHttpClient(
                session_factory=FetcherSession,
                headers=DEFAULT_JSON_HEADERS,
                timeout_sec=timeout_sec,
                min_delay_sec=config.scraper.min_delay_sec,
                max_delay_sec=config.scraper.max_delay_sec,
                delay_fn=self.polite_delay,
                log_fn=self._info,
                source_label="wttj",
                stop_event=self._stop_event,
                rate_limiter=config.scraper.rate_limiter,
                rate_limit_profile="single_host_api",
                network_guard=config.scraper.network_guard,
            )

        def _process_candidate(
            client: ScraplingHttpClient,
            idx: int,
            total: int,
            seed_offer: JobOffer,
        ) -> Optional[JobOffer]:
            canon_url = canonicalize_url(seed_offer.url)
            api_url = build_wttj_api_url(seed_offer.url)
            if not api_url:
                return None
            self._info(
                f"[wttj] Fetching detail {idx}/{total}: "
                f"{seed_offer.company} — {seed_offer.title}"
            )
            try:
                payload = client.get_json(api_url)
            except RuntimeError as exc:
                msg = str(exc)
                if "HTTP 404" in msg or "HTTP 410" in msg:
                    self._info(f"[wttj]   skipped closed/removed offer ({msg})")
                    self._record_outcome(canon_url, "NOT_FOUND", msg)
                    if checkpoint is not None:
                        checkpoint.mark_candidate(self.source_name, canon_url, "SKIPPED")
                    return None
                raise
            if not isinstance(payload, dict):
                raise ValueError("Unexpected non-object JSON payload")

            parsed = parse_wttj_detail_payload(
                payload,
                seed_offer.url,
                seed={
                    "job_id": seed_offer.job_id,
                    "title": seed_offer.title,
                    "company": seed_offer.company,
                    "location": seed_offer.location,
                    "contract_type": seed_offer.contract_type,
                    "posted_date": seed_offer.posted_date,
                    "language": seed_offer.language,
                },
            )
            if not parsed["is_active"]:
                self._info(f"[wttj]   skipped inactive/archived offer: {parsed['title']}")
                self._record_outcome(canon_url, "NOT_FOUND", "inactive/archived")
                if checkpoint is not None:
                    checkpoint.mark_candidate(self.source_name, canon_url, "SKIPPED")
                return None

            desc = parsed["description"]
            lang = detect_language(
                desc or parsed["title"],
                default=parsed["language"] or seed_offer.language or "fr",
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
                experience_hint=parsed["experience_hint"],
                filters=filters,
                check_keywords=False,
            )
            if not detail_decision.keep:
                if "experience" in detail_decision.reason or "contract" in detail_decision.reason:
                    self._info(f"[wttj]   skipped ({detail_decision.reason})")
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
            source_profile="single_host_api",
            min_delay_sec=config.scraper.min_delay_sec,
            max_delay_sec=config.scraper.max_delay_sec,
            active_sources=config.scraper.active_sources_count,
            item_count=len(candidates),
            jobs_limit=jobs_limit,
        )
        if detail_plan.mode == "auto":
            self._info(
                f"[auto-threads] wttj: start={detail_plan.initial_workers}, "
                f"max={detail_plan.max_workers} ({detail_plan.reason})"
            )
        controller = AdaptiveConcurrencyController(
            detail_plan,
            log_fn=self._info,
            source_label="wttj",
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
            source_label="wttj",
            stop_event=self._stop_event,
            controller=controller,
        )
        self._info(f"[wttj] Total collected: {len(collected)} full-description France offer(s).")
        return collected
