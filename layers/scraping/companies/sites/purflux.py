"""Purflux Group direct career-site scraper (https://purflux-group.layan.eu/fr/, Layan)."""

from __future__ import annotations

import re
import threading
from typing import Callable, ClassVar, Iterator, Optional
from urllib.parse import urljoin

from scrapling.parser import Selector

from layers.scraping.utils.dedup import canonicalize_url
from layers.scraping.utils.geo import has_foreign_marker, infer_contract_from_text
from shared.models import SearchConfig
from layers.scraping.base import ScraplingHttpClient, html_to_clean_text
from layers.scraping.companies.base import BaseCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawJobDetail, RawListing

_DATE_SEG_RE = re.compile(r"^\d{2}/\d{2}/\d{4}$")
_START_SOON_RE = re.compile(r"^d[eè]s que possible$", re.IGNORECASE)
_CONTRACT_LABELS = {"cdi", "cdd", "stage", "alternance", "apprentissage", "interim", "intérim", "vie", "freelance"}


def clean_purflux_location(raw_location: str) -> str:
    """Append ', France' to bare French site names on Purflux's French Layan portal."""
    raw = " ".join((raw_location or "").split()).strip()
    if not raw:
        return "France"
    if "," in raw or "france" in raw.lower():
        return raw
    if not has_foreign_marker(raw, strict_short_codes=True):
        return f"{raw}, France"
    return raw


def parse_purflux_listings(html: str, meta: CompanyMeta) -> list[RawListing]:
    """Parse `a[href^='/fr/offer-']` cards from Purflux's Layan career portal."""
    if not html:
        return []
    doc = Selector(html)
    root = (meta.base_url or meta.careers_url).rstrip("/") + "/"
    listings: list[RawListing] = []
    seen_urls: set[str] = set()

    for anchor in doc.css('a[href^="/fr/offer-"]'):
        href = str(anchor.attrib.get("href") or "").strip()
        clean_url = canonicalize_url(urljoin(root, href))
        if not clean_url or clean_url in seen_urls:
            continue
        seen_urls.add(clean_url)

        raw_text = str(anchor.get_all_text(separator="|", strip=True) or "").strip()
        segments = [s.strip() for s in raw_text.split("|") if s.strip()]
        if not segments:
            continue

        # Typical shapes:
        # [dept, title, date/"Dès que possible", location, contract]
        # [title, date, location]
        contract_type = ""
        location = ""
        department = ""
        work_segments: list[str] = []
        for seg in segments:
            low = seg.lower()
            if _DATE_SEG_RE.match(seg) or _START_SOON_RE.match(seg):
                continue
            if low in _CONTRACT_LABELS and not contract_type:
                contract_type = infer_contract_from_text(seg) or seg.upper()
                continue
            work_segments.append(seg)

        if not work_segments:
            continue
        if len(work_segments) >= 3:
            department = work_segments[0]
            title = work_segments[1]
            location = work_segments[2]
        elif len(work_segments) == 2:
            title = work_segments[0]
            location = work_segments[1]
        else:
            title = work_segments[0]
            location = "France"

        if not contract_type:
            contract_type = infer_contract_from_text(title)

        slug = clean_url.rstrip("/").rsplit("/", 1)[-1].removeprefix("offer-")
        listings.append(
            RawListing(
                external_id=slug,
                title=title,
                url=clean_url,
                location=location,
                contract_type=contract_type,
                department=department,
                description="",
            )
        )
    return listings


class PurfluxScraper(BaseCompanyScraper):
    """Purflux Group careers scraper for its Layan HTML portal."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="purflux",
        name="Purflux Group",
        careers_url="https://purflux-group.layan.eu/fr/",
        adapter="layan",
        base_url="https://purflux-group.layan.eu",
        domain="purfluxgroup.com",
        default_location="France",
        detail_profile="single_host_html",
        request_headers="browser",
    )

    def normalize_location(
        self,
        raw_location: str,
        all_locations: tuple[str, ...] = (),
    ) -> str:
        return clean_purflux_location(raw_location)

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
        html = client.get(f"{self.meta.base_url.rstrip('/')}/fr/")
        rows = parse_purflux_listings(html, self.meta)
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
        containers = doc.css("main, article, .offer-content, .job-description, #offer-detail")
        raw_html = str(containers[0].html_content or "") if containers else html
        desc = html_to_clean_text(raw_html, unescape=True)
        return RawJobDetail(description=desc, html=raw_html)
