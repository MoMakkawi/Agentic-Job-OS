"""Astemo France direct career-site scraper (https://www.careers.astemo.com/fr/jobs/)."""

from __future__ import annotations

import re
import threading
from typing import Callable, ClassVar, Iterator, Optional
from urllib.parse import urlencode, urljoin

from scrapling.parser import Selector

from layers.scraping.utils.dedup import canonicalize_url
from shared.models import SearchConfig
from layers.scraping.base import (
    ScraplingHttpClient,
    find_job_posting_jsonld,
    format_jsonld_location,
    html_to_clean_text,
    normalize_iso_date,
)
from layers.scraping.companies.base import BaseCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawJobDetail, RawListing

_ASTEMO_ID_RE = re.compile(r"/fr/jobs/(j\d+)(?:/|$)", re.IGNORECASE)
_PAGE_RE = re.compile(r"[?&]page=(\d+)")


def parse_astemo_listings(
    html: str,
    meta: CompanyMeta,
    *,
    current_page: int = 1,
) -> tuple[list[RawListing], bool]:
    """Parse job cards from Astemo's `/fr/jobs/` HTML page."""
    if not html:
        return [], False
    doc = Selector(html)
    root = (meta.base_url or meta.careers_url).rstrip("/") + "/"
    listings: list[RawListing] = []
    seen_urls: set[str] = set()

    for anchor in doc.css('a[href*="/fr/jobs/j"]'):
        href = str(anchor.attrib.get("href") or "").strip()
        if "/saved-jobs/" in href:
            continue
        m_id = _ASTEMO_ID_RE.search(href)
        if not m_id:
            continue
        clean_url = canonicalize_url(urljoin(root, href))
        if not clean_url or clean_url in seen_urls:
            continue
        title = str(anchor.get_all_text(separator=" ", strip=True) or "").strip()
        if not title:
            continue
        seen_urls.add(clean_url)
        listings.append(
            RawListing(
                external_id=m_id.group(1).upper(),
                title=title,
                url=clean_url,
                location="France",
                description="",
            )
        )

    has_next = False
    for a in doc.css('a[href*="page="]'):
        href = str(a.attrib.get("href") or "")
        m_p = _PAGE_RE.search(href)
        if m_p and int(m_p.group(1)) > current_page:
            has_next = True
            break

    return listings, has_next


def parse_astemo_detail(html: str, meta: CompanyMeta) -> RawJobDetail:
    """Parse an Astemo job detail HTML page via JSON-LD JobPosting (fallback to main/article)."""
    doc = Selector(html or "")
    jp = find_job_posting_jsonld(doc)
    raw_html = ""
    description = ""
    location = ""
    posted_date = ""
    contract_type = ""

    if jp:
        raw_html = str(jp.get("description") or "")
        description = html_to_clean_text(raw_html, unescape=True)
        posted_date = normalize_iso_date(jp.get("datePosted"))
        emp = jp.get("employmentType")
        emp_str = str(emp[0] if isinstance(emp, list) and emp else (emp or "")).upper()
        if "FULL_TIME" in emp_str:
            contract_type = "CDI"
        elif "CONTRACT" in emp_str or "TEMP" in emp_str:
            contract_type = "CDD"
        elif "INTERN" in emp_str:
            contract_type = "Stage"
        fmt_loc, country = format_jsonld_location(jp.get("jobLocation"))
        if fmt_loc and country == "FR" and "france" not in fmt_loc.lower():
            location = f"{fmt_loc}, France"
        else:
            location = fmt_loc

    if not description:
        containers = doc.css("main, article, .job-description")
        if containers:
            raw_html = str(containers[0].html_content or "")
            description = html_to_clean_text(raw_html, unescape=True)

    return RawJobDetail(
        description=description,
        html=raw_html,
        contract_type=contract_type,
        location=location,
        posted_date=posted_date,
    )


class AstemoScraper(BaseCompanyScraper):
    """Astemo France careers scraper."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="astemo",
        name="Astemo",
        careers_url="https://www.careers.astemo.com/fr/jobs/",
        adapter="custom",
        base_url="https://www.careers.astemo.com",
        domain="astemo.com",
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
        seen_urls: set[str] = set()
        page = 1
        loc_q = (location_override if location_override is not None else ("France" if config.france_only else "")).strip()

        while True:
            if stop_event is not None and stop_event.is_set():
                return
            if max_pages > 0 and page > max_pages:
                return
            params: dict[str, object] = {}
            if loc_q:
                params["country"] = loc_q
            if page > 1:
                params["page"] = page
            qs = f"?{urlencode(params)}" if params else ""
            url = f"{self.meta.base_url.rstrip('/')}/fr/jobs/{qs}"
            html = client.get(url)
            rows, has_next = parse_astemo_listings(html, self.meta, current_page=page)
            if not rows:
                return
            new_rows = [r for r in rows if r.url not in seen_urls]
            if not new_rows:
                return
            for r in new_rows:
                seen_urls.add(r.url)
            log(f"[company:{self.meta.slug}] Page {page}: fetched {len(new_rows)} listing(s).")
            for listing in new_rows:
                if stop_event is not None and stop_event.is_set():
                    return
                yield listing
            if not has_next:
                return
            page += 1

    def fetch_detail(
        self,
        client: ScraplingHttpClient,
        listing: RawListing,
        config: SearchConfig,
    ) -> Optional[RawJobDetail]:
        html = client.get(listing.url)
        return parse_astemo_detail(html, self.meta)
