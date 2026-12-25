"""Motherson direct career-site scraper (https://careers.motherson.com/en/country/france, Next.js)."""

from __future__ import annotations

import json
import re
import threading
from typing import Any, Callable, ClassVar, Iterator, Optional

from layers.scraping.utils.dedup import canonicalize_url
from shared.models import SearchConfig
from layers.scraping.base import ScraplingHttpClient, html_to_clean_text
from layers.scraping.companies.base import BaseCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawJobDetail, RawListing

_NEXT_DATA_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)


def _extract_next_data_props(html: str) -> dict[str, Any]:
    m = _NEXT_DATA_RE.search(html or "")
    if not m:
        return {}
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return {}
    props = (data.get("props") or {}).get("pageProps")
    return props if isinstance(props, dict) else {}


def parse_motherson_listings(html: str, meta: CompanyMeta) -> list[RawListing]:
    """Parse `allJobs` from Motherson's Next.js `__NEXT_DATA__` payload on `/en/jobs`."""
    props = _extract_next_data_props(html)
    all_jobs = props.get("allJobs")
    if not isinstance(all_jobs, list):
        return []

    root = (meta.base_url or meta.careers_url).rstrip("/")
    listings: list[RawListing] = []
    for job in all_jobs:
        if not isinstance(job, dict):
            continue
        job_id = str(job.get("id") or "").strip()
        title = str(job.get("title") or "").strip()
        slug = str(job.get("slug") or "").strip()
        if not job_id or not title or not slug:
            continue

        loc_obj = job.get("location") if isinstance(job.get("location"), dict) else {}
        city = str(loc_obj.get("name") or "").strip()
        country_obj = loc_obj.get("country") if isinstance(loc_obj.get("country"), dict) else {}
        country = str(country_obj.get("name") or "").strip()
        if city and country:
            location = f"{city}, {country}"
        elif city:
            location = city
        elif country:
            location = country
        else:
            st = str(job.get("searchTerms") or "").lower()
            location = "France" if "france" in st else ""

        url = canonicalize_url(f"{root}/en/job/{slug}")
        if not url:
            continue
        comp_obj = job.get("company") if isinstance(job.get("company"), dict) else {}
        listings.append(
            RawListing(
                external_id=job_id,
                title=title,
                url=url,
                location=location,
                business_unit=str(comp_obj.get("name") or "").strip(),
                description="",
            )
        )
    return listings


def parse_motherson_detail(html: str) -> RawJobDetail:
    """Parse a Motherson `/en/job/<slug>` Next.js detail page."""
    props = _extract_next_data_props(html)
    job = props.get("job") if isinstance(props.get("job"), dict) else {}
    text_parts: list[str] = []
    html_parts: list[str] = []
    for key in ("introduction", "tasks", "profile", "whatWeOffer"):
        raw = str(job.get(key) or "").strip()
        if not raw:
            continue
        html_parts.append(raw)
        cleaned = html_to_clean_text(raw, unescape=True)
        if cleaned:
            text_parts.append(cleaned)

    loc_obj = job.get("location") if isinstance(job.get("location"), dict) else {}
    city = str(loc_obj.get("name") or "").strip()
    country_obj = loc_obj.get("country") if isinstance(loc_obj.get("country"), dict) else {}
    country = str(country_obj.get("name") or "").strip()
    location = f"{city}, {country}" if (city and country) else (city or country)

    return RawJobDetail(
        description="\n\n".join(text_parts).strip(),
        html="\n".join(html_parts),
        location=location,
        apply_url=str(job.get("applyUrl") or "").strip(),
    )


class MothersonScraper(BaseCompanyScraper):
    """Motherson careers scraper reading Next.js `__NEXT_DATA__` payloads."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="motherson",
        name="Motherson",
        careers_url="https://careers.motherson.com/en/country/france",
        adapter="custom",
        base_url="https://careers.motherson.com",
        domain="motherson.com",
        default_location="France",
        detail_profile="single_host_html",
        request_headers="browser",
    )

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
        log = log_fn or (lambda msg: print(msg))
        html = client.get(f"{self.meta.base_url.rstrip('/')}/en/jobs")
        rows = parse_motherson_listings(html, self.meta)
        log(f"[company:{self.meta.slug}] Page 1: fetched {len(rows)} listing(s).")
        for listing in rows:
            if stop_event is not None and stop_event.is_set():
                return
            yield listing

    def fetch_detail(
        self,
        client: ScraplingHttpClient,
        listing: RawListing,
        config: SearchConfig,
    ) -> Optional[RawJobDetail]:
        html = client.get(listing.url)
        return parse_motherson_detail(html)
