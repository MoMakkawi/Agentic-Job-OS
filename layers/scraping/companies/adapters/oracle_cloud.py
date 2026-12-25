"""Reusable Oracle Recruiting Cloud (ORC) career-portal adapter (e.g. Garrett Motion)."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterator, Optional
from urllib.parse import quote

from layers.scraping.utils.concurrency import compute_concurrency_plan
from layers.scraping.utils.dedup import canonicalize_url
from shared.models import SearchConfig
from layers.scraping.base import (
    HumanInterventionRequiredError,
    NetworkOfflineError,
    ScraplingHttpClient,
    ScrapingCancelledError,
    html_to_clean_text,
    normalize_iso_date,
)
from layers.scraping.companies.base import BaseCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawJobDetail, RawListing

ORACLE_CLOUD_MAX_LIMIT = 25
_FACETS_LIST = (
    "LOCATIONS%3BWORK_LOCATIONS%3BWORKPLACE_TYPES%3BTITLES%3B"
    "CATEGORIES%3BORGANIZATIONS%3BPOSTING_DATES%3BFLEX_FIELDS"
)


def build_oracle_list_url(
    base_url: str,
    site: str,
    *,
    offset: int = 0,
    limit: int = ORACLE_CLOUD_MAX_LIMIT,
) -> str:
    """Build the Oracle Recruiting Cloud public requisitions list REST URL."""
    root = (base_url or "").rstrip("/")
    clamped = min(ORACLE_CLOUD_MAX_LIMIT, max(1, int(limit)))
    return (
        f"{root}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
        f"?onlyData=true&expand=requisitionList.secondaryLocations,flexFieldsFacet.values"
        f"&finder=findReqs;siteNumber={quote((site or '').strip(), safe='')},"
        f"facetsList={_FACETS_LIST},limit={clamped},offset={max(0, int(offset))}"
    )


def build_oracle_detail_url(base_url: str, site: str, req_id: str) -> str:
    """Build the Oracle Recruiting Cloud single-requisition detail REST URL."""
    root = (base_url or "").rstrip("/")
    encoded_id = quote(str(req_id).strip(), safe="")
    encoded_site = quote((site or "").strip(), safe="")
    return (
        f"{root}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
        f"?expand=all&onlyData=true&finder=ById;Id=%22{encoded_id}%22,siteNumber={encoded_site}"
    )


def build_oracle_public_url(
    base_url: str,
    site: str,
    req_id: str,
    *,
    lang: str = "en",
) -> str:
    """Build the public human-facing Oracle Candidate Experience job URL."""
    root = (base_url or "").rstrip("/")
    encoded_site = quote((site or "").strip(), safe="")
    encoded_id = quote(str(req_id).strip(), safe="")
    return f"{root}/hcmUI/CandidateExperience/{lang}/sites/{encoded_site}/job/{encoded_id}"


def parse_oracle_listing(
    req: dict[str, Any],
    meta: CompanyMeta,
    *,
    site: str,
    lang: str = "en",
) -> Optional[RawListing]:
    """Convert one Oracle `requisitionList` object into a typed RawListing."""
    if not isinstance(req, dict):
        return None
    req_id = str(req.get("Id") or "").strip()
    title = str(req.get("Title") or "").strip()
    if not req_id or not title:
        return None

    primary_loc = str(req.get("PrimaryLocation") or "").strip()
    country = str(req.get("PrimaryLocationCountry") or "").strip().upper()
    if country == "FR" and primary_loc and "france" not in primary_loc.lower():
        primary_loc = f"{primary_loc}, France"

    sec_locs: list[str] = []
    raw_sec = req.get("secondaryLocations")
    if isinstance(raw_sec, list):
        for s_item in raw_sec:
            if isinstance(s_item, dict):
                name = str(s_item.get("Name") or "").strip()
                if name:
                    sec_locs.append(name)

    url = canonicalize_url(build_oracle_public_url(meta.base_url, site, req_id, lang=lang))
    if not url:
        return None

    return RawListing(
        external_id=req_id,
        title=title,
        url=url,
        location=primary_loc,
        all_locations=tuple(sec_locs),
        contract_type=str(req.get("ContractType") or "").strip(),
        posted_date=normalize_iso_date(req.get("PostedDate")),
        department=str(req.get("Department") or "").strip(),
        business_unit=str(req.get("Organization") or "").strip(),
        work_mode=str(req.get("WorkplaceType") or "").strip(),
        description="",
    )


def parse_oracle_detail(payload: dict[str, Any]) -> RawJobDetail:
    """Convert an Oracle `recruitingCEJobRequisitionDetails` payload into a typed RawJobDetail."""
    item: dict[str, Any] = {}
    if isinstance(payload, dict):
        items = payload.get("items")
        if isinstance(items, list) and items and isinstance(items[0], dict):
            item = items[0]
        else:
            item = payload

    text_parts: list[str] = []
    html_parts: list[str] = []
    for field_name in (
        "ExternalDescriptionStr",
        "ExternalResponsibilitiesStr",
        "ExternalQualificationsStr",
    ):
        raw_html = str(item.get(field_name) or "").strip()
        if not raw_html:
            continue
        html_parts.append(raw_html)
        cleaned = html_to_clean_text(raw_html, unescape=True)
        if cleaned:
            text_parts.append(cleaned)

    location = str(item.get("PrimaryLocation") or "").strip()
    country = str(item.get("PrimaryLocationCountry") or "").strip().upper()
    if country == "FR" and location and "france" not in location.lower():
        location = f"{location}, France"

    return RawJobDetail(
        description="\n\n".join(text_parts).strip(),
        html="\n".join(html_parts),
        contract_type=str(item.get("ContractType") or "").strip(),
        location=location,
        posted_date=normalize_iso_date(item.get("ExternalPostedStartDate") or item.get("PostedDate")),
        work_mode=str(item.get("WorkplaceType") or "").strip(),
    )


class OracleCloudCompanyScraper(BaseCompanyScraper):
    """Reusable adapter for career sites hosted on Oracle Recruiting Cloud (ORC)."""

    site: str = ""
    lang: str = "en"
    page_size: int = ORACLE_CLOUD_MAX_LIMIT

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
            raise ValueError(f"Oracle Cloud site '{self.meta.slug}' requires meta.base_url.")
        if not self.site:
            raise ValueError(f"Oracle Cloud site '{self.meta.slug}' requires site.")

        log = log_fn or (lambda msg: print(msg))
        label = f"company:{self.meta.slug}"
        eff_limit = min(ORACLE_CLOUD_MAX_LIMIT, max(1, int(self.page_size)))

        offset = 0
        page = 0
        first_url = build_oracle_list_url(
            self.meta.base_url, self.site, offset=offset, limit=eff_limit
        )
        payload = client.get_json(first_url)
        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list) or not items or not isinstance(items[0], dict):
            return
        head = items[0]
        reqs = head.get("requisitionList")
        if not isinstance(reqs, list) or not reqs:
            return

        try:
            total_count = int(head.get("TotalJobsCount") or 0)
        except (TypeError, ValueError):
            total_count = 0

        page += 1
        actual_step = len(reqs)
        offset += actual_step
        log(
            f"[{label}] Page {page}: fetched {actual_step} listing(s) "
            f"({offset}/{total_count or '?'})."
        )

        for req in reqs:
            if stop_event is not None and stop_event.is_set():
                return
            listing = parse_oracle_listing(req, self.meta, site=self.site, lang=self.lang)
            if listing is not None:
                yield listing

        if total_count > 0 and offset >= total_count:
            return
        if max_pages > 0 and page >= max_pages:
            return

        if total_count > offset and config.scraper.concurrency != 1:
            offsets: list[int] = []
            off = offset
            while off < total_count:
                if max_pages > 0 and (page + len(offsets)) >= max_pages:
                    break
                offsets.append(off)
                off += actual_step

            if len(offsets) >= 2:
                page_workers = compute_concurrency_plan(
                    config.scraper.concurrency,
                    source_profile="single_host_api",
                    min_delay_sec=config.scraper.min_delay_sec,
                    max_delay_sec=config.scraper.max_delay_sec,
                    active_sources=config.scraper.active_sources_count,
                    item_count=len(offsets),
                ).max_workers
                if page_workers > 1:
                    lock = threading.Lock()
                    local_stop = threading.Event()
                    idx_iter = iter(enumerate(offsets, start=page + 1))
                    page_results: dict[int, list[dict[str, Any]]] = {}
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
                                p_num, p_offset = nxt
                                p_url = build_oracle_list_url(
                                    self.meta.base_url,
                                    self.site,
                                    offset=p_offset,
                                    limit=eff_limit,
                                )
                                try:
                                    p_payload = worker_client.get_json(p_url)
                                except ScrapingCancelledError:
                                    return
                                except (HumanInterventionRequiredError, NetworkOfflineError) as exc:
                                    with lock:
                                        if not blocker:
                                            blocker.append(exc)
                                        local_stop.set()
                                    return
                                p_items = p_payload.get("items") if isinstance(p_payload, dict) else None
                                p_reqs = (
                                    p_items[0].get("requisitionList")
                                    if isinstance(p_items, list) and p_items and isinstance(p_items[0], dict)
                                    else None
                                )
                                if isinstance(p_reqs, list) and p_reqs:
                                    with lock:
                                        page_results[p_num] = p_reqs
                                    log(
                                        f"[{label}] Page {p_num}: fetched {len(p_reqs)} listing(s) "
                                        f"({min(p_offset + len(p_reqs), total_count)}/{total_count})."
                                    )

                    with ThreadPoolExecutor(max_workers=page_workers) as ex:
                        futs = [ex.submit(_page_worker) for _ in range(page_workers)]
                        for fut in futs:
                            fut.result()

                    for p_num in sorted(page_results):
                        for req in page_results[p_num]:
                            if stop_event is not None and stop_event.is_set():
                                return
                            listing = parse_oracle_listing(
                                req, self.meta, site=self.site, lang=self.lang
                            )
                            if listing is not None:
                                yield listing
                    if blocker:
                        raise blocker[0]
                    return

        while True:
            if stop_event is not None and stop_event.is_set():
                return
            if max_pages > 0 and page >= max_pages:
                return

            url = build_oracle_list_url(
                self.meta.base_url, self.site, offset=offset, limit=eff_limit
            )
            payload = client.get_json(url)
            items = payload.get("items") if isinstance(payload, dict) else None
            if not isinstance(items, list) or not items or not isinstance(items[0], dict):
                return
            reqs = items[0].get("requisitionList")
            if not isinstance(reqs, list) or not reqs:
                return

            page += 1
            offset += len(reqs)
            log(
                f"[{label}] Page {page}: fetched {len(reqs)} listing(s) "
                f"({offset}/{total_count or '?'})."
            )

            for req in reqs:
                if stop_event is not None and stop_event.is_set():
                    return
                listing = parse_oracle_listing(req, self.meta, site=self.site, lang=self.lang)
                if listing is not None:
                    yield listing

            if total_count > 0 and offset >= total_count:
                return

    def fetch_detail(
        self,
        client: ScraplingHttpClient,
        listing: RawListing,
        config: SearchConfig,
    ) -> Optional[RawJobDetail]:
        detail_url = build_oracle_detail_url(self.meta.base_url, self.site, listing.external_id)
        payload = client.get_json(detail_url)
        return parse_oracle_detail(payload)
