"""Trèves Group direct career-site scraper (https://www.treves-group.com/offres-d-emploi)."""

from __future__ import annotations

import re
import threading
from typing import Callable, ClassVar, Iterator, Optional
from urllib.parse import urljoin

from scrapling.parser import Selector

from layers.scraping.utils.dedup import canonicalize_url
from layers.scraping.utils.geo import infer_contract_from_text
from shared.models import SearchConfig
from layers.scraping.base import ScraplingHttpClient, html_to_clean_text
from layers.scraping.companies.base import BaseCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawJobDetail, RawListing

_TRAILING_ID_RE = re.compile(r"-(\d+)$")


def parse_treves_listings(html: str, meta: CompanyMeta) -> list[RawListing]:
    """Parse `a[href^='/offres-d-emploi/']` cards from Trèves Group's careers page."""
    if not html:
        return []
    doc = Selector(html)
    root = (meta.base_url or meta.careers_url).rstrip("/") + "/"
    listings: list[RawListing] = []
    seen_urls: set[str] = set()

    for anchor in doc.css('a[href^="/offres-d-emploi/"]'):
        href = str(anchor.attrib.get("href") or "").strip()
        clean_url = canonicalize_url(urljoin(root, href))
        if not clean_url or clean_url in seen_urls:
            continue
        seen_urls.add(clean_url)

        raw_text = str(anchor.get_all_text(separator="|", strip=True) or "").strip()
        segments = [" ".join(s.split()) for s in raw_text.split("|") if s.strip()]
        if not segments:
            continue

        # Typical shape: [Title, "56803 PLOERMEL CEDEX", "FRANCE", Category, Contract]
        title = segments[0]
        city = segments[1] if len(segments) > 1 else ""
        country = segments[2] if len(segments) > 2 else ""
        department = segments[3] if len(segments) > 3 else ""
        raw_contract = segments[4] if len(segments) > 4 else ""

        if city and country:
            country_disp = country.title() if country.isupper() else country
            location = f"{city}, {country_disp}"
        else:
            location = city or country

        contract_type = infer_contract_from_text(raw_contract) or infer_contract_from_text(title) or raw_contract
        slug = clean_url.rstrip("/").rsplit("/", 1)[-1]
        m_id = _TRAILING_ID_RE.search(slug)
        external_id = m_id.group(1) if m_id else slug

        listings.append(
            RawListing(
                external_id=external_id,
                title=title,
                url=clean_url,
                location=location,
                contract_type=contract_type,
                department=department,
                description="",
            )
        )
    return listings


class TrevesScraper(BaseCompanyScraper):
    """Trèves Group careers scraper for its custom French HTML portal."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="treves",
        name="Trèves Group",
        careers_url="https://www.treves-group.com/offres-d-emploi",
        adapter="custom",
        base_url="https://www.treves-group.com",
        domain="treves-group.com",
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
        html = client.get(f"{self.meta.base_url.rstrip('/')}/offres-d-emploi")
        rows = parse_treves_listings(html, self.meta)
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
        doc = Selector(html or "")
        containers = doc.css("main, article, .job-description")
        raw_html = str(containers[0].html_content or "") if containers else html
        desc = html_to_clean_text(raw_html, unescape=True)
        return RawJobDetail(description=desc, html=raw_html)
