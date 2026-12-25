"""TE Connectivity direct career-site scraper (https://careers.te.com/, SuccessFactors sitemap)."""

from __future__ import annotations

import html as html_lib
import re
import threading
from datetime import datetime
from typing import Callable, ClassVar, Iterator, Optional
from urllib.parse import unquote

from layers.scraping.utils.dedup import canonicalize_url
from layers.scraping.utils.geo import extract_french_location, has_foreign_marker
from shared.models import SearchConfig
from layers.scraping.base import ScraplingHttpClient
from layers.scraping.companies.adapters.successfactors import (
    SuccessFactorsCompanyScraper,
    parse_successfactors_detail,
)
from layers.scraping.companies.models import CompanyMeta, RawJobDetail, RawListing

_LOC_RE = re.compile(r"<loc>(.*?)</loc>", re.IGNORECASE)
_JOB_SLUG_RE = re.compile(r"/job/([^/]+)/(\d+)/?(?:[?#].*)?$", re.IGNORECASE)
_DIGITS_RE = re.compile(r"\b\d+\b")
_TE_POSTING_DATE_RE = re.compile(r"Posting Start Date:\s*(\d{1,2})/(\d{1,2})/(\d{2,4})", re.IGNORECASE)


def parse_te_sitemap_listings(xml_text: str, meta: CompanyMeta) -> list[RawListing]:
    """Parse `<loc>` job entries from TE Connectivity's SuccessFactors `sitemap.xml`.

    Strips numeric postal codes before French-city matching so 5-digit foreign postal
    codes (e.g. Germany `75365`, Mexico `85747`, Morocco `90100`) never trigger false
    positives in `layers.scraping.utils.geo.is_in_france`.
    """
    listings: list[RawListing] = []
    seen_urls: set[str] = set()
    for raw_loc in _LOC_RE.findall(xml_text or ""):
        url = canonicalize_url(html_lib.unescape(raw_loc.strip()))
        if not url or url in seen_urls:
            continue
        m = _JOB_SLUG_RE.search(url)
        if not m:
            continue
        seen_urls.add(url)
        raw_slug = unquote(m.group(1)).replace("-", " ").strip()
        job_id = m.group(2)
        title = " ".join(raw_slug.split())
        if not title:
            continue

        slug_no_nums = " ".join(_DIGITS_RE.sub(" ", title).split())
        if has_foreign_marker(slug_no_nums, strict_short_codes=False):
            location = slug_no_nums
        else:
            fr_city = extract_french_location(slug_no_nums)
            location = f"{fr_city}, France" if fr_city else slug_no_nums

        listings.append(
            RawListing(
                external_id=job_id,
                title=title,
                url=url,
                location=location,
                description="",
            )
        )
    return listings


class TeConnectivityScraper(SuccessFactorsCompanyScraper):
    """TE Connectivity scraper reading `sitemap.xml` (since `/search/` is JS-rendered)."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="te_connectivity",
        name="TE Connectivity",
        careers_url="https://careers.te.com/?locale=fr_FR",
        adapter="successfactors",
        base_url="https://careers.te.com",
        domain="te.com",
        default_location="France",
        detail_profile="single_host_html",
        request_headers="browser",
    )

    locale: str = "en_US"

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
        xml_text = client.get(f"{self.meta.base_url.rstrip('/')}/sitemap.xml")
        rows = parse_te_sitemap_listings(xml_text, self.meta)
        log(f"[company:{self.meta.slug}] Sitemap: parsed {len(rows)} listing(s).")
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
        detail = parse_successfactors_detail(html, self.meta)
        if not detail.posted_date and detail.description:
            m_dt = _TE_POSTING_DATE_RE.search(detail.description)
            if m_dt:
                mm, dd, yy = m_dt.group(1), m_dt.group(2), m_dt.group(3)
                year = int(yy) + (2000 if len(yy) == 2 else 0)
                try:
                    detail = RawJobDetail(
                        description=detail.description,
                        html=detail.html,
                        contract_type=detail.contract_type,
                        location=detail.location,
                        posted_date=datetime(year, int(mm), int(dd)).strftime("%Y-%m-%d"),
                        apply_url=detail.apply_url,
                        work_mode=detail.work_mode,
                        extra=detail.extra,
                    )
                except ValueError:
                    pass
        return detail
