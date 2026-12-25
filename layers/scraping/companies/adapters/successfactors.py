"""Reusable SAP SuccessFactors Recruiting Marketing (RMK / J2W) adapter."""

from __future__ import annotations

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Callable, Iterator, Optional
from urllib.parse import urlencode, urljoin

from scrapling.parser import Selector

from layers.scraping.utils.concurrency import compute_concurrency_plan
from layers.scraping.utils.dedup import canonicalize_url
from shared.models import SearchConfig
from layers.scraping.base import (
    HumanInterventionRequiredError,
    NetworkOfflineError,
    ScraplingHttpClient,
    ScrapingCancelledError,
    find_job_posting_jsonld,
    format_jsonld_location,
    html_to_clean_text,
    normalize_iso_date,
)
from layers.scraping.companies.base import BaseCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawJobDetail, RawListing

_PAGINATION_TOTAL_RE = re.compile(r"(?:of|de|sur|von|di)\s+(\d[\d,.\s]*)", re.IGNORECASE)
_SHOWING_SINGLE_RE = re.compile(r"\bshowing\s+(\d[\d,.\s]*)\s+jobs?\b", re.IGNORECASE)
_JOB_ID_URL_RE = re.compile(r"/(\d+)/?(?:[?#].*)?$")
_SF_FULL_DATE_RE = re.compile(
    r"^[A-Za-z]{3}\s+([A-Za-z]{3})\s+(\d{1,2})\s+\d{2}:\d{2}:\d{2}\s+[A-Z]+\s+(\d{4})$"
)
_FR_SUFFIX_RE = re.compile(r",\s*FR\s*$", re.IGNORECASE)
_FR_POSTAL_SUFFIX_RE = re.compile(r",\s*FR\s*,\s*[\w-]+\s*$", re.IGNORECASE)


def _resolve_sf_country_code(location: str) -> str:
    raw = (location or "").strip().lower()
    if raw in {"france", "fr"}:
        return "FR"
    if len(raw) == 2 and raw.isascii() and raw.isalpha():
        return raw.upper()
    return ""


def build_successfactors_search_url(
    base_url: str,
    *,
    startrow: int = 0,
    query: str = "",
    location: str = "",
    country_code: str = "",
    locale: str = "",
) -> str:
    """Build a SuccessFactors RMK `/search/` HTML listing URL."""
    root = (base_url or "").rstrip("/")
    params: dict[str, Any] = {
        "createNewAlert": "false",
        "q": query,
        "sortColumn": "referencedate",
        "sortDirection": "desc",
        "startrow": max(0, int(startrow)),
    }
    cc = (country_code or "").strip().upper()
    loc = (location or "").strip()
    if cc:
        params["optionsFacetsDD_country"] = cc
    elif loc:
        params["locationsearch"] = loc
    if (locale or "").strip():
        params["locale"] = locale.strip()
    return f"{root}/search/?{urlencode(params)}"


def parse_successfactors_date(raw: str) -> str:
    """Parse SuccessFactors date strings into ISO YYYY-MM-DD."""
    text = (raw or "").strip()
    if not text:
        return ""
    if re.match(r"^\d{4}-\d{2}-\d{2}", text):
        return normalize_iso_date(text)

    m_full = _SF_FULL_DATE_RE.match(text)
    if m_full:
        try:
            dt = datetime.strptime(f"{m_full.group(1)} {m_full.group(2)} {m_full.group(3)}", "%b %d %Y")
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            pass

    for fmt in ("%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


def parse_successfactors_total(html: str) -> int:
    """Extract total result count from SuccessFactors table or tile result labels."""
    if not html:
        return 0
    doc = Selector(html)
    labels = doc.css(".paginationLabel, #tile-search-results-label")
    for el in labels:
        txt = str(el.get_all_text(separator=" ", strip=True) or "").strip()
        m = _PAGINATION_TOTAL_RE.search(txt)
        if m:
            digits = re.sub(r"\D+", "", m.group(1))
            if digits:
                return int(digits)
        m_single = _SHOWING_SINGLE_RE.search(txt)
        if m_single:
            digits = re.sub(r"\D+", "", m_single.group(1))
            if digits:
                return int(digits)
    return 0


def clean_successfactors_location(raw_location: str) -> str:
    """Expand trailing ', FR' (or ', FR, <postal>' / standalone 'FR') to 'France'."""
    raw = " ".join((raw_location or "").split()).strip()
    if not raw:
        return ""
    if raw.upper() == "FR":
        return "France"
    if _FR_POSTAL_SUFFIX_RE.search(raw):
        return _FR_POSTAL_SUFFIX_RE.sub(", France", raw)
    if _FR_SUFFIX_RE.search(raw):
        return _FR_SUFFIX_RE.sub(", France", raw)
    return raw


def _tile_field_text(scope: Any, primary_css: str, fallback_css: str) -> str:
    els = scope.css(primary_css) or scope.css(fallback_css)
    if not els:
        return ""
    return str(els[0].get_all_text(separator=" ", strip=True) or "").strip()


def parse_successfactors_listings(html: str, meta: CompanyMeta) -> list[RawListing]:
    """Parse `tr.data-row` (table view) or `li.job-tile` (tile view) from SuccessFactors RMK."""
    if not html:
        return []
    doc = Selector(html)
    root = (meta.base_url or meta.careers_url).rstrip("/") + "/"
    listings: list[RawListing] = []

    for row in doc.css("tr.data-row"):
        links = row.css("a.jobTitle-link")
        if not links:
            continue
        link = links[0]
        title = str(link.get_all_text(separator=" ", strip=True) or "").strip()
        href = str(link.attrib.get("href") or "").strip()
        if not title or not href:
            continue
        clean_url = canonicalize_url(urljoin(root, href))
        if not clean_url:
            continue

        m_id = _JOB_ID_URL_RE.search(clean_url)
        external_id = m_id.group(1) if m_id else clean_url.rstrip("/").rsplit("/", 1)[-1]

        loc_els = row.css("span.jobLocation")
        raw_loc = str(loc_els[0].get_all_text(separator=" ", strip=True) or "").strip() if loc_els else ""
        date_els = row.css("span.jobDate")
        raw_date = str(date_els[0].get_all_text(separator=" ", strip=True) or "").strip() if date_els else ""
        dept_els = row.css("span.jobDepartment")
        dept = str(dept_els[0].get_all_text(separator=" ", strip=True) or "").strip() if dept_els else ""

        listings.append(
            RawListing(
                external_id=external_id,
                title=title,
                url=clean_url,
                location=raw_loc,
                posted_date=parse_successfactors_date(raw_date),
                department=dept,
                description="",
            )
        )

    if listings:
        return listings

    for tile in doc.css("li.job-tile"):
        desktop = tile.css("div.sub-section-desktop")
        scope = desktop[0] if desktop else tile
        links = scope.css("a.jobTitle-link")
        if not links:
            continue
        link = links[0]
        title = str(link.get_all_text(separator=" ", strip=True) or "").strip()
        href = str(link.attrib.get("href") or tile.attrib.get("data-url") or "").strip()
        if not title or not href:
            continue
        clean_url = canonicalize_url(urljoin(root, href))
        if not clean_url:
            continue

        m_id = _JOB_ID_URL_RE.search(clean_url)
        external_id = m_id.group(1) if m_id else clean_url.rstrip("/").rsplit("/", 1)[-1]

        raw_loc = _tile_field_text(
            scope,
            "div[id$='-location-value']",
            "div.section-field.location div",
        )
        raw_date = _tile_field_text(
            scope,
            "div[id$='-date-value']",
            "div.section-field.date div",
        )
        dept = _tile_field_text(
            scope,
            "div[id$='-department-value']",
            "div.section-field.department div",
        )

        listings.append(
            RawListing(
                external_id=external_id,
                title=title,
                url=clean_url,
                location=raw_loc,
                posted_date=parse_successfactors_date(raw_date),
                department=dept,
                description="",
            )
        )
    return listings


def parse_successfactors_detail(html: str, meta: CompanyMeta) -> RawJobDetail:
    """Parse a SuccessFactors RMK single-job detail HTML page."""
    doc = Selector(html or "")
    root = (meta.base_url or meta.careers_url).rstrip("/") + "/"
    jp = find_job_posting_jsonld(doc)

    raw_html = ""
    description = ""
    desc_els = doc.css("span.jobdescription, div.jobdescription")
    if desc_els:
        raw_html = str(desc_els[0].html_content or "")
        description = html_to_clean_text(raw_html, unescape=True)
    if not description:
        display_els = doc.css("div.jobDisplay, div.job")
        if display_els:
            raw_html = str(display_els[0].html_content or "")
            description = html_to_clean_text(raw_html, unescape=True)
    if not description and jp and jp.get("description"):
        raw_html = str(jp["description"])
        description = html_to_clean_text(raw_html, unescape=True)

    posted_date = ""
    meta_dates = doc.css('meta[itemprop="datePosted"]')
    if meta_dates:
        posted_date = parse_successfactors_date(str(meta_dates[0].attrib.get("content") or ""))
    if not posted_date:
        prop_dates = doc.css('span[data-careersite-propertyid="date"]')
        if prop_dates:
            posted_date = parse_successfactors_date(
                str(prop_dates[0].get_all_text(separator=" ", strip=True) or "")
            )
    if not posted_date and jp and jp.get("datePosted"):
        posted_date = parse_successfactors_date(str(jp["datePosted"]))

    apply_url = ""
    for a in doc.css('a.apply, a[href*="/talentcommunity/apply/"]'):
        href = str(a.attrib.get("href") or "").strip()
        if href and href != "#" and not href.lower().startswith("javascript:"):
            apply_url = urljoin(root, href)
            break

    location = ""
    loc_els = doc.css('span.jobGeoLocation, span[data-careersite-propertyid="location"]')
    if loc_els:
        location = str(loc_els[0].get_all_text(separator=" ", strip=True) or "").strip()
    if not location and jp and jp.get("jobLocation"):
        formatted, country = format_jsonld_location(jp.get("jobLocation"))
        if formatted and country == "FR":
            location = f"{formatted}, France"
        else:
            location = formatted

    return RawJobDetail(
        description=description,
        html=raw_html,
        location=location,
        posted_date=posted_date,
        apply_url=apply_url,
    )


class SuccessFactorsCompanyScraper(BaseCompanyScraper):
    """Reusable adapter for career sites hosted on SAP SuccessFactors RMK."""

    page_size: int = 25
    locale: str = ""

    def normalize_location(
        self,
        raw_location: str,
        all_locations: tuple[str, ...] = (),
    ) -> str:
        cleaned = clean_successfactors_location(raw_location)
        if cleaned:
            return cleaned
        for alt in all_locations:
            alt_clean = clean_successfactors_location(alt)
            if alt_clean:
                return alt_clean
        return ""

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
            raise ValueError(f"SuccessFactors site '{self.meta.slug}' requires meta.base_url.")

        log = log_fn or (lambda msg: print(msg))
        label = f"company:{self.meta.slug}"

        loc_query = (
            location_override
            if location_override is not None
            else (self.meta.default_location if config.france_only else "")
        ).strip()
        country_code = _resolve_sf_country_code(loc_query)
        loc_param = "" if country_code else loc_query
        query = (keyword_override or "").strip()

        startrow = 0
        page = 0
        first_url = build_successfactors_search_url(
            self.meta.base_url,
            startrow=startrow,
            query=query,
            location=loc_param,
            country_code=country_code,
            locale=self.locale,
        )
        html = client.get(first_url)
        rows = parse_successfactors_listings(html, self.meta)
        if not rows:
            return
        total_count = parse_successfactors_total(html)
        if 0 < total_count < len(rows):
            total_count = 0

        page += 1
        actual_step = len(rows)
        startrow += actual_step
        log(
            f"[{label}] Page {page}: fetched {actual_step} listing(s) "
            f"({startrow}/{total_count or '?'})."
        )

        for listing in rows:
            if stop_event is not None and stop_event.is_set():
                return
            yield listing

        if total_count > 0 and startrow >= total_count:
            return
        if max_pages > 0 and page >= max_pages:
            return

        if total_count > startrow and config.scraper.concurrency != 1:
            offsets: list[int] = []
            off = startrow
            while off < total_count:
                if max_pages > 0 and (page + len(offsets)) >= max_pages:
                    break
                offsets.append(off)
                off += actual_step

            if len(offsets) >= 2:
                page_workers = compute_concurrency_plan(
                    config.scraper.concurrency,
                    source_profile="single_host_html",
                    min_delay_sec=config.scraper.min_delay_sec,
                    max_delay_sec=config.scraper.max_delay_sec,
                    active_sources=config.scraper.active_sources_count,
                    item_count=len(offsets),
                ).max_workers
                if page_workers > 1:
                    lock = threading.Lock()
                    local_stop = threading.Event()
                    idx_iter = iter(enumerate(offsets, start=page + 1))
                    page_results: dict[int, list[RawListing]] = {}
                    blocker: list[Exception] = []

                    def _page_worker() -> None:
                        with self._create_http_client(
                            config, log_fn=log, stop_event=stop_event
                        ) as worker_client:
                            while True:
                                if local_stop.is_set() or (stop_event is not None and stop_event.is_set()):
                                    return
                                with lock:
                                    nxt = next(idx_iter, None)
                                if nxt is None:
                                    return
                                p_num, p_start = nxt
                                p_url = build_successfactors_search_url(
                                    self.meta.base_url,
                                    startrow=p_start,
                                    query=query,
                                    location=loc_param,
                                    country_code=country_code,
                                    locale=self.locale,
                                )
                                try:
                                    p_html = worker_client.get(p_url)
                                except ScrapingCancelledError:
                                    return
                                except (HumanInterventionRequiredError, NetworkOfflineError) as exc:
                                    with lock:
                                        if not blocker:
                                            blocker.append(exc)
                                        local_stop.set()
                                    return
                                p_rows = parse_successfactors_listings(p_html, self.meta)
                                if p_rows:
                                    with lock:
                                        page_results[p_num] = p_rows
                                    log(
                                        f"[{label}] Page {p_num}: fetched {len(p_rows)} listing(s) "
                                        f"({min(p_start + len(p_rows), total_count)}/{total_count})."
                                    )

                    with ThreadPoolExecutor(max_workers=page_workers) as ex:
                        futs = [ex.submit(_page_worker) for _ in range(page_workers)]
                        for fut in futs:
                            fut.result()

                    for p_num in sorted(page_results):
                        for listing in page_results[p_num]:
                            if stop_event is not None and stop_event.is_set():
                                return
                            yield listing
                    if blocker:
                        raise blocker[0]
                    return

        while True:
            if stop_event is not None and stop_event.is_set():
                return
            if max_pages > 0 and page >= max_pages:
                return

            url = build_successfactors_search_url(
                self.meta.base_url,
                startrow=startrow,
                query=query,
                location=loc_param,
                country_code=country_code,
                locale=self.locale,
            )
            html = client.get(url)
            rows = parse_successfactors_listings(html, self.meta)
            if not rows:
                return

            page += 1
            startrow += len(rows)
            log(
                f"[{label}] Page {page}: fetched {len(rows)} listing(s) "
                f"({startrow}/{total_count or '?'})."
            )

            for listing in rows:
                if stop_event is not None and stop_event.is_set():
                    return
                yield listing

            if total_count > 0 and startrow >= total_count:
                return

    def fetch_detail(
        self,
        client: ScraplingHttpClient,
        listing: RawListing,
        config: SearchConfig,
    ) -> Optional[RawJobDetail]:
        html = client.get(listing.url)
        return parse_successfactors_detail(html, self.meta)
