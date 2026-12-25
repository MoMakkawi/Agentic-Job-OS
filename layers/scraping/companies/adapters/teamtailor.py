"""Reusable Teamtailor career-portal adapter (e.g. Autoliv France / careerfrance.autoliv.com)."""

from __future__ import annotations

import re
import threading
from typing import Any, Callable, Iterator, Optional
from urllib.parse import urljoin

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

_JOB_ID_PATH_RE = re.compile(r"/jobs/(\d+)(?:[/?#-]|$)")
_PAGE_PARAM_RE = re.compile(r"[?&]page=(\d+)")
_WORK_MODE_VALUES = {"remote", "hybrid", "on-site", "onsite"}


def build_teamtailor_list_url(base_url: str, *, page: int = 1) -> str:
    """Build a Teamtailor `/jobs` listing URL."""
    root = (base_url or "").rstrip("/")
    p = max(1, int(page))
    return f"{root}/jobs" if p == 1 else f"{root}/jobs?page={p}"


def _map_teamtailor_employment(raw: Any) -> str:
    items = raw if isinstance(raw, list) else ([raw] if raw else [])
    for val in items:
        tok = str(val or "").strip().upper()
        if tok == "FULL_TIME":
            return "CDI"
        if tok in {"CONTRACTOR", "TEMPORARY"}:
            return "CDD"
        if tok == "INTERN":
            return "Stage"
        if tok == "APPRENTICE":
            return "Alternance"
    return ""


def parse_teamtailor_listings(
    html: str,
    meta: CompanyMeta,
    *,
    current_page: int = 1,
) -> tuple[list[RawListing], bool]:
    """Parse job cards and next-page presence from a Teamtailor `/jobs` HTML page."""
    if not html:
        return [], False
    doc = Selector(html)
    root = (meta.base_url or meta.careers_url).rstrip("/") + "/"
    listings: list[RawListing] = []
    seen_urls: set[str] = set()

    for anchor in doc.css("a[href*='/jobs/']"):
        href = str(anchor.attrib.get("href") or "").strip()
        m_id = _JOB_ID_PATH_RE.search(href)
        if not m_id:
            continue
        clean_url = canonicalize_url(urljoin(root, href))
        if not clean_url or clean_url in seen_urls:
            continue
        seen_urls.add(clean_url)

        raw_text = str(anchor.get_all_text(separator="|", strip=True) or "").strip()
        segments = [seg.strip() for seg in raw_text.split("|") if seg.strip() and seg.strip() != "·"]
        if not segments:
            continue

        title = segments[0]
        if len(segments) == 1:
            parent = anchor.parent
            for _ in range(2):
                if parent is None:
                    break
                if str(getattr(parent, "tag", "") or "").lower() == "li":
                    p_text = str(parent.get_all_text(separator="|", strip=True) or "").strip()
                    p_segs = [s.strip() for s in p_text.split("|") if s.strip() and s.strip() != "·"]
                    if len(p_segs) > 1:
                        segments = p_segs
                    break
                parent = getattr(parent, "parent", None)

        department = segments[1] if len(segments) > 1 else ""
        location = ""
        work_mode = ""
        for seg in segments[2:]:
            low = seg.lower()
            if low in _WORK_MODE_VALUES:
                work_mode = seg
            elif not location:
                location = seg

        if not location:
            location = meta.default_location

        listings.append(
            RawListing(
                external_id=m_id.group(1),
                title=title,
                url=clean_url,
                location=location,
                department=department,
                work_mode=work_mode,
                description="",
            )
        )

    has_next = False
    for a in doc.css("a[href*='page=']"):
        href = str(a.attrib.get("href") or "")
        m_page = _PAGE_PARAM_RE.search(href)
        if m_page and int(m_page.group(1)) > current_page:
            has_next = True
            break

    return listings, has_next


def parse_teamtailor_detail(html: str, meta: CompanyMeta) -> RawJobDetail:
    """Parse a Teamtailor job detail HTML page via Schema.org JobPosting JSON-LD."""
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
        contract_type = _map_teamtailor_employment(jp.get("employmentType"))
        formatted_loc, country = format_jsonld_location(jp.get("jobLocation"))
        if formatted_loc and country == "FR" and "france" not in formatted_loc.lower():
            location = f"{formatted_loc}, France"
        else:
            location = formatted_loc

    if not description:
        body_els = doc.css("div.prose, section.job-description, main article")
        if body_els:
            raw_html = str(body_els[0].html_content or "")
            description = html_to_clean_text(raw_html, unescape=True)

    return RawJobDetail(
        description=description,
        html=raw_html,
        contract_type=contract_type,
        location=location,
        posted_date=posted_date,
        apply_url="",
    )


class TeamtailorCompanyScraper(BaseCompanyScraper):
    """Reusable adapter for career sites hosted on Teamtailor."""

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
        if not self.meta.base_url:
            raise ValueError(f"Teamtailor site '{self.meta.slug}' requires meta.base_url.")

        log = log_fn or (lambda msg: print(msg))
        label = f"company:{self.meta.slug}"
        seen_urls: set[str] = set()
        page = 1

        while True:
            if stop_event is not None and stop_event.is_set():
                return
            if max_pages > 0 and page > max_pages:
                return

            list_url = build_teamtailor_list_url(self.meta.base_url, page=page)
            html = client.get(list_url)
            rows, has_next = parse_teamtailor_listings(html, self.meta, current_page=page)
            if not rows:
                return

            new_rows = [r for r in rows if r.url not in seen_urls]
            if not new_rows:
                return
            for r in new_rows:
                seen_urls.add(r.url)

            log(f"[{label}] Page {page}: fetched {len(new_rows)} listing(s).")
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
        return parse_teamtailor_detail(html, self.meta)
