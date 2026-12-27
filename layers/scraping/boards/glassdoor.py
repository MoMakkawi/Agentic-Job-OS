"""Glassdoor scraper powered by Scrapling (FetcherSession + Selector).

Reads Glassdoor search results (`/Emploi/france-...-emplois-SRCH_...htm` on
`glassdoor.fr` or `/Job/france-...-jobs-SRCH_...htm` on `glassdoor.com`) using
the shared `ScraplingHttpClient`.

Important Glassdoor behavior:
- Search pages return HTTP 200 SSR HTML with both DOM job cards
  (`li[data-test="jobListing"]`) and Next.js App Router RSC payload
  (`self.__next_f.push([1, "..."])`) containing `"jobListings":[...]`.
- Directly requesting `/job-listing/...htm?jl=<id>` may return HTTP 403,
  whereas requesting `<search_url>?jl=<listingId>` returns HTTP 200 with that
  job's full description rendered in `[class*="JobDetails_jobDescription"]`.
- We therefore store the canonical `/job-listing/...htm?jl=<id>` URL on
  `JobOffer.url`, reuse the inline description already rendered on the search
  page when it matches a candidate, and fetch `<search_url>?jl=<id>` for the
  remaining candidates.
"""

from __future__ import annotations

import json
import math
import queue
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from scrapling.fetchers import FetcherSession
from scrapling.parser import Selector

from layers.cleaning.filters import (
    filter_detailed_offer,
    filter_listing_candidate,
    filters_from_config,
)
from layers.scraping.base import (
    BaseScraper,
    DEFAULT_BROWSER_HEADERS,
    HumanInterventionRequiredError,
    NetworkOfflineError,
    ScraplingHttpClient,
    ScrapingCancelledError,
    find_job_posting_jsonld,
    format_jsonld_location,
    html_to_clean_text,
    node_text,
    normalize_iso_date,
    run_streaming_detail_fetch,
)
from layers.scraping.boards.hellowork import deduplicate_search_keywords
from layers.scraping.utils.concurrency import (
    AdaptiveConcurrencyController,
    compute_concurrency_plan,
)
from layers.scraping.utils.dedup import canonicalize_url, compute_content_hash, detect_language
from layers.scraping.utils.extractor import extract_offer_metadata
from layers.scraping.utils.geo import fold_accents, infer_contract_from_text
from shared.models import JobOffer, JobStatus, SearchConfig

_GD_JL_PARAM_RE = re.compile(r"(?:[?&](?:jl|jobListingId)=(\d+))", re.IGNORECASE)
_GD_COUNT_RE = re.compile(
    r"(\d[\d\s\u00a0\u202f.,]*)\s*(?:emploi|job|r[ée]sultat|result)",
    re.IGNORECASE,
)
_GD_REL_AGE_RE = re.compile(
    r"(\d+)\s*(min(?:ute)?s?|h(?:eure)?s?|hr?s?|j(?:our)?s?|d(?:ay)?s?|sem(?:aine)?s?|w(?:eek)?s?|mois|mo)\+?",
    re.IGNORECASE,
)
_GD_RSC_PUSH_RE = re.compile(r"self\.__next_f\.push\(\[1,", re.DOTALL)
_GD_FROM_AGE_BUCKETS = (1, 3, 7, 14, 30)
_GD_CARDS_PER_PAGE = 30
_GD_MAX_PAGES = 30


def extract_glassdoor_job_id(url_or_id: str) -> str:
    """Extract normalized Glassdoor job_id ('gd-<digits>') from a URL or raw ID."""
    raw = str(url_or_id or "").strip()
    if not raw:
        return ""
    if raw.isdigit():
        return f"gd-{raw}"
    m = _GD_JL_PARAM_RE.search(raw)
    if m:
        return f"gd-{m.group(1)}"
    low = raw.lower()
    if low.startswith("gd-") and low[3:].isdigit():
        return low
    return ""


def _extract_raw_listing_id(url_or_id: str) -> str:
    jid = extract_glassdoor_job_id(url_or_id)
    return jid[3:] if jid.startswith("gd-") else ""


def slugify_keyword(keyword: str) -> str:
    """Convert a search keyword into a Glassdoor URL slug."""
    folded = fold_accents(keyword or "").lower()
    return re.sub(r"[^a-z0-9]+", "-", folded).strip("-")


def parse_glassdoor_age(value: Any, now: Optional[datetime] = None) -> str:
    """Convert Glassdoor age text ('3j', '30j+', '5d', '24h', 'Hier') or ageInDays to YYYY-MM-DD."""
    if value is None or isinstance(value, bool):
        return ""
    ref = now or datetime.now(timezone.utc)
    if isinstance(value, (int, float)):
        days = max(0, int(value))
        return (ref - timedelta(days=days)).strftime("%Y-%m-%d")

    raw = str(value).strip().lower()
    if not raw:
        return ""
    if raw.isdigit():
        return (ref - timedelta(days=max(0, int(raw)))).strftime("%Y-%m-%d")
    if any(tok in raw for tok in ("aujourd", "today", "just posted", "à l'instant", "a l'instant")):
        return ref.strftime("%Y-%m-%d")
    if re.search(r"\b(?:hier|yesterday)\b", raw):
        return (ref - timedelta(days=1)).strftime("%Y-%m-%d")

    m = _GD_REL_AGE_RE.search(raw)
    if not m:
        return ""
    qty = int(m.group(1))
    unit = m.group(2).lower()
    if unit.startswith(("min", "h")):
        dt = ref - timedelta(hours=qty if unit.startswith("h") else 0)
    elif unit.startswith(("j", "d")):
        dt = ref - timedelta(days=qty)
    elif unit.startswith(("sem", "w")):
        dt = ref - timedelta(weeks=qty)
    elif unit.startswith("mo"):
        dt = ref - timedelta(days=qty * 30)
    else:
        return ""
    return dt.strftime("%Y-%m-%d")


def _normalize_origin(base_url: str) -> str:
    raw = (base_url or "").strip() or "https://www.glassdoor.com"
    parts = urlsplit(raw if "://" in raw else f"https://{raw}")
    scheme = (parts.scheme or "https").lower()
    netloc = (parts.netloc or "www.glassdoor.com").lower()
    if scheme == "http" and ("glassdoor.com" in netloc or "glassdoor.fr" in netloc):
        scheme = "https"
    return f"{scheme}://{netloc}"


def _with_query_param(url: str, key: str, value: str) -> str:
    parts = urlsplit(url)
    pairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False) if k != key]
    pairs.append((key, value))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), ""))


def _pick_from_age_bucket(max_age_days: Optional[int]) -> Optional[int]:
    if max_age_days is None or max_age_days <= 0 or max_age_days > 30:
        return None
    for bucket in _GD_FROM_AGE_BUCKETS:
        if bucket >= max_age_days:
            return bucket
    return None


def build_search_url(
    base_url: str,
    keyword: str,
    *,
    france_only: bool = True,
    page: int = 1,
    max_age_days: Optional[int] = None,
) -> str:
    """Build a Glassdoor search results URL for France or global keyword queries."""
    origin = _normalize_origin(base_url)
    slug = slugify_keyword(keyword)
    ip = f"_IP{page}" if page > 1 else ""
    is_fr_host = "glassdoor.fr" in origin.lower()

    if france_only:
        if slug:
            ko_start = len("france-")
            ko_end = ko_start + len(slug)
            if is_fr_host:
                path = f"/Emploi/france-{slug}-emplois-SRCH_IL.0,6_IN86_KO{ko_start},{ko_end}{ip}.htm"
            else:
                path = f"/Job/france-{slug}-jobs-SRCH_IL.0,6_IN86_KO{ko_start},{ko_end}{ip}.htm"
        else:
            path = (
                f"/Emploi/france-emplois-SRCH_IL.0,6_IN86{ip}.htm"
                if is_fr_host
                else f"/Job/france-jobs-SRCH_IL.0,6_IN86{ip}.htm"
            )
    else:
        if slug:
            path = f"/Job/{slug}-jobs-SRCH_KO0,{len(slug)}{ip}.htm"
        else:
            path = f"/Job/jobs{ip}.htm"

    url = f"{origin}{path}"
    bucket = _pick_from_age_bucket(max_age_days)
    if bucket is not None:
        url = _with_query_param(url, "fromAge", str(bucket))
    return url


def _extract_rsc_payload(doc: Selector) -> str:
    """Decode and concatenate Next.js App Router `self.__next_f.push([1, ...])` chunks."""
    chunks: list[str] = []
    decoder = json.JSONDecoder()
    for script in doc.css("script"):
        text = str(script.text or "")
        if "self.__next_f.push(" not in text:
            continue
        for match in _GD_RSC_PUSH_RE.finditer(text):
            pos = match.end()
            while pos < len(text) and text[pos].isspace():
                pos += 1
            if pos >= len(text) or text[pos] != '"':
                continue
            try:
                decoded, _ = decoder.raw_decode(text, pos)
            except json.JSONDecodeError:
                continue
            if isinstance(decoded, str):
                chunks.append(decoded)
    return "".join(chunks)


_GD_JOB_LISTINGS_RE = re.compile(r'"jobListings"\s*:\s*')


def _extract_rsc_job_listings(rsc_text: str) -> list[dict[str, Any]]:
    """Extract the `jobListings` array from decoded Glassdoor RSC text."""
    if not rsc_text:
        return []
    decoder = json.JSONDecoder()
    for match in _GD_JOB_LISTINGS_RE.finditer(rsc_text):
        pos = match.end()
        if pos >= len(rsc_text) or rsc_text[pos] != "[":
            continue
        try:
            arr, _ = decoder.raw_decode(rsc_text, pos)
            if isinstance(arr, list) and arr:
                return [item for item in arr if isinstance(item, dict)]
        except json.JSONDecodeError:
            continue
    return []


def _clean_rsc_str(val: Any) -> str:
    """Return a trimmed string, dropping Next.js RSC reference placeholders like '$51'."""
    if val is None:
        return ""
    s = str(val).strip()
    if re.match(r"^\$[0-9a-zA-Z]+(?::|$)", s):
        return ""
    return s


def _parse_total_pages(doc: Selector) -> int:
    for sel in ('[data-test="search-title"]', "h1"):
        for el in doc.css(sel):
            txt = node_text(el)
            if not txt:
                continue
            m = _GD_COUNT_RE.search(txt)
            if not m:
                continue
            digits = re.sub(r"[^\d]", "", m.group(1))
            if digits and int(digits) > 0:
                return max(1, min(_GD_MAX_PAGES, math.ceil(int(digits) / _GD_CARDS_PER_PAGE)))
    return 1


def _extract_inline_job_details(doc: Selector) -> tuple[str, str, str]:
    """Return (listing_id, title, clean_description) for the currently selected right-pane job."""
    desc_nodes = (
        doc.css('[class*="JobDetails_jobDescription"]')
        or doc.css('[data-test="job-description"]')
        or doc.css("#JobDescriptionContainer")
    )
    if not desc_nodes:
        return "", "", ""
    desc_html = str(getattr(desc_nodes[0], "html_content", "") or "")
    desc_text = html_to_clean_text(desc_html) if desc_html else node_text(desc_nodes[0])
    desc_text = desc_text.strip()
    if not desc_text:
        return "", "", ""

    selected_id = ""
    selected_title = ""
    title_nodes = doc.css('[id^="jd-job-title"]')
    if title_nodes:
        el = title_nodes[0]
        selected_title = node_text(el)
        el_id = str((el.attrib or {}).get("id") or "")
        m = re.search(r"(\d+)$", el_id)
        if m:
            selected_id = m.group(1)

    if not selected_id:
        selected_cards = doc.css('li[data-test="jobListing"][class*="selected"]')
        if selected_cards:
            raw = str((selected_cards[0].attrib or {}).get("data-jobid") or "").strip()
            if raw.isdigit():
                selected_id = raw

    return selected_id, selected_title, desc_text


def _extract_dom_company(card: Any) -> str:
    for sel in (
        '[class*="EmployerProfile_compactEmployerName"]',
        '[class*="EmployerProfile_employerName"]',
        '[data-test="employer-name"]',
    ):
        els = card.css(sel)
        if els:
            txt = node_text(els[0])
            if txt:
                return txt
    return ""


def _parse_dom_cards(doc: Selector, origin: str) -> tuple[list[str], dict[str, dict[str, Any]]]:
    order: list[str] = []
    by_id: dict[str, dict[str, Any]] = {}
    for card in doc.css('li[data-test="jobListing"]'):
        attrib = card.attrib or {}
        title_links = card.css('a[data-test="job-title"]') or card.css('a[href*="/job-listing/"]')
        href = str((title_links[0].attrib or {}).get("href") or "").strip() if title_links else ""
        raw_id = str(attrib.get("data-jobid") or "").strip()
        if not raw_id.isdigit():
            raw_id = _extract_raw_listing_id(href)
        if not raw_id:
            continue

        title = node_text(title_links[0]) if title_links else ""
        loc_els = card.css('[data-test="emp-location"]') or card.css('[data-test="location"]')
        location = node_text(loc_els[0]) if loc_els else ""
        age_els = card.css('[data-test="job-age"]')
        age_text = node_text(age_els[0]) if age_els else ""
        snip_els = card.css('[data-test="descSnippet"]')
        snippet = node_text(snip_els[0]) if snip_els else ""
        company = _extract_dom_company(card)
        card_text = fold_accents(node_text(card)).lower()
        easy_apply = "Yes" if ("candidature facile" in card_text or "easy apply" in card_text) else ""

        full_url = ""
        if href:
            full_url = canonicalize_url(urljoin(origin, href))

        if raw_id not in by_id:
            order.append(raw_id)
        by_id[raw_id] = {
            "raw_id": raw_id,
            "url": full_url,
            "title": title,
            "company": company,
            "location": location,
            "posted_date": parse_glassdoor_age(age_text),
            "snippet": snippet,
            "easy_apply": easy_apply,
        }
    return order, by_id


def parse_search_page(
    html: str,
    search_url: str,
    base_url: str = "https://www.glassdoor.com",
) -> tuple[list[dict[str, Any]], int]:
    """Parse a Glassdoor search results HTML page into (offer_seeds, last_page)."""
    doc = Selector(html or "")
    origin = _normalize_origin(search_url or base_url)
    dom_order, dom_by_id = _parse_dom_cards(doc, origin)
    rsc_items = _extract_rsc_job_listings(_extract_rsc_payload(doc))

    seeds: list[dict[str, Any]] = []
    seen_raw_ids: set[str] = set()

    for item in rsc_items:
        jv = item.get("jobview") if isinstance(item.get("jobview"), dict) else item
        if not isinstance(jv, dict):
            continue
        job_obj = jv.get("job") if isinstance(jv.get("job"), dict) else {}
        header = jv.get("header") if isinstance(jv.get("header"), dict) else {}
        overview = jv.get("overview") if isinstance(jv.get("overview"), dict) else {}

        raw_id_val = job_obj.get("listingId") or header.get("listingId") or header.get("jobListingId")
        raw_id = str(raw_id_val or "").strip()
        if not raw_id.isdigit():
            continue
        if raw_id in seen_raw_ids:
            continue
        seen_raw_ids.add(raw_id)

        dom = dom_by_id.get(raw_id, {})
        employer = header.get("employer") if isinstance(header.get("employer"), dict) else {}

        title = _clean_rsc_str(job_obj.get("jobTitleText") or header.get("jobTitleText")) or str(dom.get("title") or "")
        company = (
            _clean_rsc_str(header.get("employerNameFromSearch"))
            or _clean_rsc_str(employer.get("shortName"))
            or _clean_rsc_str(overview.get("shortName"))
            or _clean_rsc_str(employer.get("name"))
            or str(dom.get("company") or "")
        )
        location = _clean_rsc_str(header.get("locationName")) or str(dom.get("location") or "")

        fragments = job_obj.get("descriptionFragmentsText")
        snippet = ""
        if isinstance(fragments, list):
            snippet = " ".join(str(x).strip() for x in fragments if str(x).strip())
        if not snippet:
            snippet = str(dom.get("snippet") or "")

        posted_date = parse_glassdoor_age(header.get("ageInDays")) or str(dom.get("posted_date") or "")

        raw_easy = header.get("easyApply")
        if isinstance(raw_easy, bool):
            easy_apply = "Yes" if raw_easy else "No"
        else:
            easy_apply = str(dom.get("easy_apply") or "")

        rsc_link = _clean_rsc_str(header.get("jobLink")) or _clean_rsc_str(header.get("seoJobLink"))
        if dom.get("url"):
            offer_url = str(dom["url"])
        elif rsc_link:
            offer_url = canonicalize_url(urljoin(origin, rsc_link))
        else:
            offer_url = f"{origin}/job-listing/job-JV_KO0,3.htm?jl={raw_id}"

        detail_fetch_url = _with_query_param(search_url or origin, "jl", raw_id)
        contract_type = infer_contract_from_text(title) or infer_contract_from_text(snippet)

        seeds.append(
            {
                "job_id": f"gd-{raw_id}",
                "url": offer_url,
                "detail_fetch_url": detail_fetch_url,
                "title": title.strip(),
                "company": company.strip(),
                "location": location.strip(),
                "contract_type": contract_type,
                "posted_date": posted_date,
                "easy_apply": easy_apply,
                "snippet": snippet,
            }
        )

    for raw_id in dom_order:
        if raw_id in seen_raw_ids:
            continue
        seen_raw_ids.add(raw_id)
        dom = dom_by_id[raw_id]
        offer_url = str(dom.get("url") or f"{origin}/job-listing/job-JV_KO0,3.htm?jl={raw_id}")
        detail_fetch_url = _with_query_param(search_url or origin, "jl", raw_id)
        title = str(dom.get("title") or "").strip()
        snippet = str(dom.get("snippet") or "")
        seeds.append(
            {
                "job_id": f"gd-{raw_id}",
                "url": offer_url,
                "detail_fetch_url": detail_fetch_url,
                "title": title,
                "company": str(dom.get("company") or "").strip(),
                "location": str(dom.get("location") or "").strip(),
                "contract_type": infer_contract_from_text(title) or infer_contract_from_text(snippet),
                "posted_date": str(dom.get("posted_date") or ""),
                "easy_apply": str(dom.get("easy_apply") or ""),
                "snippet": snippet,
            }
        )

    if seeds:
        inline_id, inline_title, inline_desc = _extract_inline_job_details(doc)
        if inline_desc:
            matched_seed: Optional[dict[str, Any]] = None
            if inline_id:
                target_jid = f"gd-{inline_id}"
                matched_seed = next((s for s in seeds if s["job_id"] == target_jid), None)
            if matched_seed is None and inline_title:
                norm_inline = re.sub(r"\s+", " ", fold_accents(inline_title).lower()).strip()
                matched_seed = next(
                    (
                        s
                        for s in seeds
                        if re.sub(r"\s+", " ", fold_accents(s["title"]).lower()).strip() == norm_inline
                    ),
                    None,
                )
            if matched_seed is None and not inline_id and not inline_title:
                matched_seed = seeds[0]
            if matched_seed is not None:
                matched_seed["inline_description"] = inline_desc

    last_page = _parse_total_pages(doc)
    return seeds, last_page


def _extract_dom_apply_easy(doc: Selector) -> str:
    for sel in ('[data-test="applyButton"]', '[data-test="easyApply"]', 'button[class*="applyButton"]'):
        for el in doc.css(sel):
            txt = fold_accents(node_text(el)).lower()
            if "candidature facile" in txt or "easy apply" in txt or "candidature simplifiee" in txt:
                return "Yes"
    return ""


def _build_parsed_offer(
    *,
    url: str,
    title: str,
    company: str,
    location: str,
    address_country: str,
    contract_type: str,
    posted_date: str,
    description: str,
    seed: dict[str, Any],
    html: str = "",
    jsonld: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    job_id = str(seed.get("job_id") or extract_glassdoor_job_id(url)).strip()
    if not contract_type:
        contract_type = infer_contract_from_text(title) or infer_contract_from_text(description)

    extracted = extract_offer_metadata(
        description=description,
        title=title,
        html=html,
        source="glassdoor",
        jsonld=jsonld,
    )
    seed_easy = str(seed.get("easy_apply") or "").strip()
    if not extracted.get("easy_apply") and seed_easy in ("Yes", "No"):
        extracted["easy_apply"] = seed_easy
    elif extracted.get("easy_apply") == "No" and seed_easy == "Yes":
        extracted["easy_apply"] = "Yes"

    return {
        "job_id": job_id,
        "url": canonicalize_url(url),
        "title": title,
        "company": company,
        "location": location,
        "address_country": address_country,
        "contract_type": contract_type,
        "posted_date": posted_date,
        "description": description,
        "experience_hint": "",
        **extracted,
    }


def parse_detail_page(
    html: str,
    url: str,
    seed: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Parse a Glassdoor job detail page (or `<search_url>?jl=<id>`) into structured fields."""
    seed = seed or {}
    doc = Selector(html or "")
    jp = find_job_posting_jsonld(doc)

    title = str(seed.get("title") or "").strip()
    company = str(seed.get("company") or "").strip()
    location = str(seed.get("location") or "").strip()
    address_country = ""
    contract_type = str(seed.get("contract_type") or "").strip()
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
        if not location and jp_loc:
            location = jp_loc
        if jp.get("datePosted"):
            posted_date = normalize_iso_date(jp.get("datePosted")) or posted_date
        emp_type = jp.get("employmentType")
        if isinstance(emp_type, list) and emp_type:
            emp_type = emp_type[0]
        if isinstance(emp_type, str) and emp_type.strip():
            ct_map = {
                "FULL_TIME": "CDI",
                "CONTRACTOR": "CDD",
                "TEMPORARY": "CDD",
                "INTERN": "Stage",
                "PART_TIME": "Temps partiel",
            }
            mapped = ct_map.get(emp_type.strip().upper(), "")
            if mapped and not contract_type:
                contract_type = mapped
        if jp.get("description"):
            description = html_to_clean_text(str(jp["description"]))

    if not description:
        for sel in (
            '[class*="JobDetails_jobDescription"]',
            '[data-test="job-description"]',
            "#JobDescriptionContainer",
        ):
            nodes = doc.css(sel)
            if nodes:
                raw_html = str(getattr(nodes[0], "html_content", "") or "")
                txt = html_to_clean_text(raw_html) if raw_html else node_text(nodes[0])
                if txt.strip():
                    description = txt.strip()
                    break

    if not title:
        title_nodes = doc.css('[id^="jd-job-title"]') or doc.css("h1")
        if title_nodes:
            title = node_text(title_nodes[0])

    if not company:
        comp_nodes = doc.css('[class*="EmployerProfile_employerNameHeading"]')
        if comp_nodes:
            company = node_text(comp_nodes[0])

    if not location:
        loc_nodes = doc.css('[data-test="location"]')
        if loc_nodes:
            location = node_text(loc_nodes[0])

    seed_copy = dict(seed)
    dom_easy = _extract_dom_apply_easy(doc)
    if dom_easy == "Yes":
        seed_copy["easy_apply"] = "Yes"

    return _build_parsed_offer(
        url=url,
        title=title,
        company=company,
        location=location,
        address_country=address_country,
        contract_type=contract_type,
        posted_date=posted_date,
        description=description,
        seed=seed_copy,
        html=html,
        jsonld=jp,
    )


class GlassdoorScraper(BaseScraper):
    """Fetches job offers and full descriptions from Glassdoor via Scrapling."""

    source_name = "glassdoor"

    def scrape(
        self,
        config: SearchConfig,
        max_pages: Optional[int] = None,
        max_jobs: Optional[int] = None,
        keyword_override: Optional[str] = None,
    ) -> list[JobOffer]:
        raw_pages = config.scraper.max_pages if max_pages is None else max_pages
        pages_limit = raw_pages if (raw_pages and raw_pages > 0) else 0
        raw_jobs = config.scraper.max_jobs_per_run if max_jobs is None else max_jobs
        jobs_limit = raw_jobs if (raw_jobs and raw_jobs > 0) else 0
        timeout_sec = max(15.0, config.scraper.timeout_ms / 1000.0)
        is_sequential = config.scraper.concurrency == 1

        active_keywords = (
            [keyword_override]
            if keyword_override
            else (deduplicate_search_keywords(config.keywords) or ["Product Manager"])
        )
        checkpoint = self._checkpoint
        if checkpoint is not None and not keyword_override:
            done_units = checkpoint.get_completed_units(self.source_name)
            before_kw = len(active_keywords)
            active_keywords = [kw for kw in active_keywords if f"kw:{kw}" not in done_units]
            skipped_kw = before_kw - len(active_keywords)
            if skipped_kw > 0:
                self._info(
                    f"[glassdoor] Resuming from checkpoint — skipping {skipped_kw} already-scanned keyword(s) "
                    f"({len(active_keywords)} remaining)."
                )
        filters = filters_from_config(config)

        matched_seeds: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        seed_lock = threading.Lock()
        collected: list[JobOffer] = []
        detail_queue: Optional[queue.Queue[Optional[dict[str, Any]]]] = None
        skipped_known_count = 0
        pending_from_checkpoint: list[dict[str, Any]] = []

        if checkpoint is not None:
            for seed in checkpoint.load_pending_candidates(self.source_name):
                canon = canonicalize_url(str(seed.get("url") or ""))
                if not canon:
                    continue
                if self._should_skip_url(canon):
                    checkpoint.mark_candidate(self.source_name, canon, "SKIPPED")
                    continue
                jid = str(seed.get("job_id") or "")
                if jid:
                    seen_ids.add(jid)
                matched_seeds.append(seed)
                pending_from_checkpoint.append(seed)
            if pending_from_checkpoint:
                self._info(
                    f"[glassdoor] Loaded {len(pending_from_checkpoint)} pending detail candidate(s) from checkpoint."
                )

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

        def _scan_keyword(
            http: ScraplingHttpClient,
            kw: str,
            stop_event: Optional[threading.Event] = None,
        ) -> None:
            nonlocal skipped_known_count
            page_num = 1
            last_page = 1
            completed_cleanly = True
            while True:
                if self._is_stopped() or (stop_event is not None and stop_event.is_set()):
                    completed_cleanly = False
                    break
                if pages_limit and page_num > pages_limit:
                    break
                search_url = build_search_url(
                    base_url=config.glassdoor_url,
                    keyword=kw,
                    france_only=config.france_only,
                    page=page_num,
                    max_age_days=config.max_age_days,
                )
                self._info(f"[glassdoor] Search page {page_num} ({kw}): {search_url}")
                try:
                    html = http.get(search_url, partial_offers=collected)
                except ScrapingCancelledError:
                    completed_cleanly = False
                    break
                except (HumanInterventionRequiredError, NetworkOfflineError):
                    completed_cleanly = False
                    raise
                except Exception as exc:
                    completed_cleanly = False
                    self._info(
                        f"[glassdoor] Warning: skipping remaining pages for '{kw}' after "
                        f"repeated request failure ({exc})."
                    )
                    break

                seeds, detected_last = parse_search_page(html, search_url, base_url=config.glassdoor_url)
                if page_num == 1:
                    last_page = detected_last
                if not seeds:
                    break

                new_on_page = 0
                kept_on_page = 0
                for seed in seeds:
                    with seed_lock:
                        if seed["job_id"] in seen_ids:
                            continue
                        seen_ids.add(seed["job_id"])
                    new_on_page += 1

                    decision = filter_listing_candidate(
                        title=str(seed["title"]),
                        company=str(seed["company"]),
                        location=str(seed["location"]),
                        contract_type=str(seed["contract_type"]),
                        posted_date=str(seed["posted_date"]),
                        filters=filters,
                        keyword_override=keyword_override,
                    )
                    if not decision.keep:
                        continue
                    seed["location"] = decision.location or seed["location"]
                    with seed_lock:
                        matched_seeds.append(seed)
                    kept_on_page += 1
                    if detail_queue is not None:
                        if self._should_skip_url(str(seed["url"])):
                            with seed_lock:
                                skipped_known_count += 1
                        else:
                            if checkpoint is not None:
                                checkpoint.save_candidates(
                                    self.source_name, [(canonicalize_url(str(seed["url"])), seed)]
                                )
                            detail_queue.put(seed)
                    elif checkpoint is not None and not self._should_skip_url(str(seed["url"])):
                        checkpoint.save_candidates(
                            self.source_name, [(canonicalize_url(str(seed["url"])), seed)]
                        )

                self._info(
                    f"[glassdoor]   page {page_num}/{last_page}: {len(seeds)} cards, "
                    f"{new_on_page} unseen, {kept_on_page} matched filters"
                )
                if new_on_page == 0 or page_num >= last_page:
                    break
                page_num += 1

            if (
                completed_cleanly
                and checkpoint is not None
                and not keyword_override
                and not self._is_stopped()
                and not (stop_event is not None and stop_event.is_set())
            ):
                checkpoint.mark_unit_done(self.source_name, f"kw:{kw}")

        def _filter_known_seeds(seeds: list[dict[str, Any]]) -> list[dict[str, Any]]:
            if not (self._known_described_urls or self._cached_skip_urls):
                return seeds
            before_count = len(seeds)
            filtered = [s for s in seeds if not self._should_skip_url(str(s["url"]))]
            skipped_existing = before_count - len(filtered)
            if skipped_existing > 0:
                self._info(
                    f"[glassdoor] Skipping {skipped_existing} already-saved/cached offer(s)."
                )
            return filtered

        def _process_detail_seed(
            http: ScraplingHttpClient,
            idx: int,
            total: int,
            seed: dict[str, Any],
        ) -> Optional[JobOffer]:
            canon_url = canonicalize_url(str(seed["url"]))
            if self._should_skip_url(canon_url):
                return None

            inline_desc = str(seed.get("inline_description") or "").strip()
            if len(inline_desc) >= 40:
                self._info(
                    f"[glassdoor] Using inline detail {idx}/{total}: "
                    f"{seed['company']} — {seed['title']}"
                )
                parsed = _build_parsed_offer(
                    url=canon_url,
                    title=str(seed.get("title") or "").strip(),
                    company=str(seed.get("company") or "").strip(),
                    location=str(seed.get("location") or "").strip(),
                    address_country="",
                    contract_type=str(seed.get("contract_type") or "").strip(),
                    posted_date=str(seed.get("posted_date") or "").strip(),
                    description=inline_desc,
                    seed=seed,
                )
            else:
                fetch_url = str(seed.get("detail_fetch_url") or seed["url"])
                self._info(
                    f"[glassdoor] Fetching detail {idx}/{total}: "
                    f"{seed['company']} — {seed['title']}"
                )
                try:
                    det_html = http.get(fetch_url, partial_offers=collected)
                except RuntimeError as exc:
                    msg = str(exc)
                    if "HTTP 404" in msg or "HTTP 410" in msg:
                        self._record_outcome(canon_url, "NOT_FOUND", msg)
                        if checkpoint is not None:
                            checkpoint.mark_candidate(self.source_name, canon_url, "SKIPPED")
                        return None
                    raise
                parsed = parse_detail_page(det_html, canon_url, seed=seed)

            desc = str(parsed["description"] or "")
            lang = detect_language(desc or str(parsed["title"]), default="fr")
            detail_decision = filter_detailed_offer(
                title=str(parsed["title"]),
                location=str(parsed["location"]),
                address_country=str(parsed.get("address_country") or ""),
                contract_type=str(parsed["contract_type"]),
                company=str(parsed["company"]),
                posted_date=str(parsed["posted_date"]),
                description=desc,
                language=lang,
                easy_apply=str(parsed["easy_apply"]),
                years_required=str(parsed["years_required"]),
                experience_hint=str(parsed["experience_hint"]),
                filters=filters,
                check_keywords=False,
            )
            if not detail_decision.keep:
                if "experience" in detail_decision.reason:
                    self._info(f"[glassdoor]   skipped ({detail_decision.reason})")
                self._record_outcome(canon_url, "FILTERED", detail_decision.reason)
                if checkpoint is not None:
                    checkpoint.mark_candidate(self.source_name, canon_url, "SKIPPED")
                return None
            if detail_decision.location:
                parsed["location"] = detail_decision.location

            if checkpoint is not None:
                checkpoint.mark_candidate(self.source_name, canon_url, "DONE")

            return JobOffer(
                job_id=str(parsed["job_id"]),
                source=self.source_name,
                title=str(parsed["title"]),
                company=str(parsed["company"]),
                location=str(parsed["location"]),
                contract_type=str(parsed["contract_type"]),
                posted_date=str(parsed["posted_date"]),
                url=str(parsed["url"]),
                description=desc,
                language=lang,
                fetched_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                content_hash=compute_content_hash(desc) if desc else "",
                status=JobStatus.NEW.value,
                easy_apply=str(parsed["easy_apply"]),
                years_required=str(parsed["years_required"]),
                required_languages=str(parsed["required_languages"]),
                language_levels=str(parsed["language_levels"]),
            )

        if is_sequential:
            with _client_factory() as http:
                for kw in active_keywords:
                    if self._is_stopped():
                        break
                    _scan_keyword(http, kw)

                if self._is_stopped():
                    return collected

                self._info(
                    f"[glassdoor] Pre-filtered {len(matched_seeds)} candidate offer(s)."
                )
                matched_seeds = _filter_known_seeds(matched_seeds)

                consecutive_errors = 0
                for idx, seed in enumerate(matched_seeds, start=1):
                    if self._is_stopped() or (jobs_limit and len(collected) >= jobs_limit):
                        break
                    try:
                        offer = _process_detail_seed(http, idx, len(matched_seeds), seed)
                        consecutive_errors = 0
                    except ScrapingCancelledError:
                        break
                    except (HumanInterventionRequiredError, NetworkOfflineError):
                        raise
                    except Exception as exc:
                        consecutive_errors += 1
                        self._info(
                            f"[glassdoor] Warning: failed to fetch detail {seed['url']} ({exc}) "
                            f"[{consecutive_errors}/5 consecutive errors]."
                        )
                        if consecutive_errors >= 5:
                            self._info(
                                "[glassdoor] Stopping detail fetch early due to persistent connection instability "
                                "(all collected offers are preserved)."
                            )
                            break
                        continue
                    if offer is not None:
                        collected.append(offer)
                        if self._on_offer is not None:
                            self._on_offer(offer)
        else:
            search_plan = compute_concurrency_plan(
                config.scraper.concurrency,
                source_profile="search_html",
                min_delay_sec=config.scraper.min_delay_sec,
                max_delay_sec=config.scraper.max_delay_sec,
                active_sources=config.scraper.active_sources_count,
                item_count=len(active_keywords),
            )
            kw_workers = search_plan.max_workers
            if search_plan.mode == "auto" and len(active_keywords) > 1:
                self._info(
                    f"[auto-threads] glassdoor search: start={search_plan.initial_workers}, "
                    f"max={search_plan.max_workers} ({search_plan.reason})"
                )

            detail_queue = queue.Queue()
            for pending_seed in pending_from_checkpoint:
                detail_queue.put(pending_seed)
            kw_stop = threading.Event()
            kw_lock = threading.Lock()
            kw_iter = iter(active_keywords)
            kw_blocker: list[HumanInterventionRequiredError] = []
            kw_offline: list[NetworkOfflineError] = []

            detail_plan = compute_concurrency_plan(
                config.scraper.concurrency,
                source_profile="single_host_html",
                min_delay_sec=config.scraper.min_delay_sec,
                max_delay_sec=config.scraper.max_delay_sec,
                active_sources=config.scraper.active_sources_count,
                jobs_limit=jobs_limit,
            )
            if detail_plan.mode == "auto":
                self._info(
                    f"[auto-threads] glassdoor: start={detail_plan.initial_workers}, "
                    f"max={detail_plan.max_workers} ({detail_plan.reason})"
                )
            controller = AdaptiveConcurrencyController(
                detail_plan,
                log_fn=self._info,
                source_label=self.source_name,
            )

            detail_result: list[JobOffer] = []
            detail_blocker: list[HumanInterventionRequiredError] = []
            detail_offline: list[NetworkOfflineError] = []
            detail_other_exc: list[BaseException] = []

            def _detail_runner() -> None:
                try:
                    offers_out = run_streaming_detail_fetch(
                        detail_queue,  # type: ignore[arg-type]
                        jobs_limit=jobs_limit,
                        client_factory=lambda: _client_factory("single_host_html"),
                        process_item=_process_detail_seed,
                        on_offer=self._on_offer,
                        log_fn=self._info,
                        source_label=self.source_name,
                        stop_event=self._stop_event,
                        controller=controller,
                        on_limit_reached=kw_stop.set,
                        total_hint_fn=lambda: len(matched_seeds) - skipped_known_count,
                    )
                    detail_result.extend(offers_out)
                except NetworkOfflineError as exc:
                    detail_offline.append(exc)
                    kw_stop.set()
                except HumanInterventionRequiredError as exc:
                    detail_blocker.append(exc)
                    kw_stop.set()
                except BaseException as exc:
                    detail_other_exc.append(exc)
                    kw_stop.set()

            detail_thread = threading.Thread(
                target=_detail_runner,
                name="glassdoor-detail-stream",
                daemon=True,
            )
            detail_thread.start()

            try:
                if not active_keywords:
                    pass
                elif kw_workers <= 1:
                    with _client_factory("search_html") as http:
                        try:
                            _scan_keyword(http, active_keywords[0], stop_event=kw_stop)
                        except NetworkOfflineError as exc:
                            kw_offline.append(exc)
                            kw_stop.set()
                        except HumanInterventionRequiredError as exc:
                            kw_blocker.append(exc)
                            kw_stop.set()
                else:
                    def _kw_worker_stream() -> None:
                        with _client_factory("search_html") as http:
                            while not (self._is_stopped() or kw_stop.is_set()):
                                with kw_lock:
                                    if self._is_stopped() or kw_stop.is_set():
                                        return
                                    kw = next(kw_iter, None)
                                if kw is None:
                                    return
                                try:
                                    _scan_keyword(http, kw, stop_event=kw_stop)
                                except ScrapingCancelledError:
                                    return
                                except NetworkOfflineError as exc:
                                    with kw_lock:
                                        if not kw_offline:
                                            kw_offline.append(exc)
                                        kw_stop.set()
                                    return
                                except HumanInterventionRequiredError as exc:
                                    with kw_lock:
                                        if not kw_blocker:
                                            kw_blocker.append(exc)
                                        kw_stop.set()
                                    return

                    with ThreadPoolExecutor(max_workers=kw_workers) as ex:
                        futures = [ex.submit(_kw_worker_stream) for _ in range(kw_workers)]
                        for fut in futures:
                            fut.result()
            finally:
                detail_queue.put(None)
                detail_thread.join()

            collected = detail_result
            if skipped_known_count > 0:
                self._info(
                    f"[glassdoor] Skipping {skipped_known_count} already-saved/cached offer(s)."
                )
            self._info(
                f"[glassdoor] Pre-filtered {len(matched_seeds)} candidate offer(s)."
            )
            if detail_other_exc:
                raise detail_other_exc[0]
            if detail_offline:
                raise detail_offline[0]
            if kw_offline:
                kw_offline[0].partial_offers = collected
                raise kw_offline[0]
            if detail_blocker:
                raise detail_blocker[0]
            if kw_blocker:
                kw_blocker[0].partial_offers = collected
                raise kw_blocker[0]

        self._info(f"[glassdoor] Total collected: {len(collected)} offer(s).")
        return collected
