"""Reusable SmartRecruiters direct-company adapter (e.g. AUMOVIO / jobs.smartrecruiters.com/Aumovio)."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterator, Optional
from urllib.parse import quote, urlencode

from layers.scraping.utils.concurrency import compute_concurrency_plan
from layers.scraping.utils.dedup import canonicalize_url
from layers.scraping.utils.geo import infer_contract_from_text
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

SMARTRECRUITERS_MAX_LIMIT = 100
_SR_API_ROOT = "https://api.smartrecruiters.com/v1/companies"
_SR_SECTIONS = ("companyDescription", "jobDescription", "qualifications", "additionalInformation")

_SR_EMPLOYMENT_MAP: tuple[tuple[str, str], ...] = (
    ("permanent", "CDI"),
    ("full-time", "CDI"),
    ("full time", "CDI"),
    ("cdi", "CDI"),
    ("fixed-term", "CDD"),
    ("fixed term", "CDD"),
    ("temporary", "CDD"),
    ("contract", "CDD"),
    ("cdd", "CDD"),
    ("internship", "Stage"),
    ("intern", "Stage"),
    ("stage", "Stage"),
    ("apprentice", "Alternance"),
    ("alternance", "Alternance"),
)


def _resolve_sr_country_code(location: str) -> str:
    raw = (location or "").strip().lower()
    if raw in {"france", "fr"}:
        return "fr"
    if len(raw) == 2 and raw.isascii() and raw.isalpha():
        return raw
    return ""


def build_smartrecruiters_list_url(
    sr_slug: str,
    *,
    offset: int = 0,
    limit: int = SMARTRECRUITERS_MAX_LIMIT,
    country: str = "",
) -> str:
    """Build the SmartRecruiters public postings list API URL."""
    clamped = min(SMARTRECRUITERS_MAX_LIMIT, max(1, int(limit)))
    params: dict[str, Any] = {
        "limit": clamped,
        "offset": max(0, int(offset)),
    }
    code = (country or "").strip().lower()
    if code:
        params["country"] = code
    encoded_slug = quote((sr_slug or "").strip(), safe="")
    return f"{_SR_API_ROOT}/{encoded_slug}/postings?{urlencode(params)}"


def build_smartrecruiters_detail_url(sr_slug: str, posting_id: str) -> str:
    """Build the SmartRecruiters public single-posting detail API URL."""
    encoded_slug = quote((sr_slug or "").strip(), safe="")
    encoded_id = quote(str(posting_id).strip(), safe="")
    return f"{_SR_API_ROOT}/{encoded_slug}/postings/{encoded_id}"


def normalize_smartrecruiters_contract(raw_employment: str, title: str = "") -> str:
    """Resolve contract type, prioritizing explicit title cues over SmartRecruiters labels.

    SmartRecruiters tenants frequently label Stage/Alternance postings as `Full-time`.
    """
    inferred = infer_contract_from_text(title)
    if inferred:
        return inferred
    low = (raw_employment or "").strip().lower()
    if not low:
        return ""
    for needle, label in _SR_EMPLOYMENT_MAP:
        if needle in low:
            return label
    return ""


def parse_smartrecruiters_listing(
    item: dict[str, Any],
    meta: CompanyMeta,
    *,
    sr_slug: str,
) -> Optional[RawListing]:
    """Convert one SmartRecruiters posting summary JSON object into a typed RawListing.

    Leaves `description=""` so `BaseCompanyScraper.scrape_company` always fetches
    full multi-section job descriptions via `fetch_detail`.
    """
    if not isinstance(item, dict):
        return None
    posting_id = str(item.get("id") or "").strip()
    title = str(item.get("name") or "").strip()
    if not posting_id or not title:
        return None

    loc_obj = item.get("location") if isinstance(item.get("location"), dict) else {}
    city = str(loc_obj.get("city") or "").strip()
    country = str(loc_obj.get("country") or "").strip()
    country_low = country.lower()
    if city and country_low == "fr":
        location = f"{city}, France"
    elif city and country:
        location = f"{city}, {country.upper()}"
    elif country_low == "fr":
        location = "France"
    else:
        location = city or country

    emp_obj = item.get("typeOfEmployment") if isinstance(item.get("typeOfEmployment"), dict) else {}
    raw_emp = str(emp_obj.get("label") or emp_obj.get("id") or "").strip()
    contract_type = normalize_smartrecruiters_contract(raw_emp, title)
    posted_date = normalize_iso_date(item.get("releasedDate"))
    url = canonicalize_url(f"https://jobs.smartrecruiters.com/{sr_slug}/{posting_id}")
    if not url:
        return None

    dept_obj = item.get("department") if isinstance(item.get("department"), dict) else {}
    comp_obj = item.get("company") if isinstance(item.get("company"), dict) else {}

    return RawListing(
        external_id=posting_id,
        title=title,
        url=url,
        location=location,
        contract_type=contract_type,
        posted_date=posted_date,
        department=str(dept_obj.get("label") or "").strip(),
        business_unit=str(comp_obj.get("name") or "").strip(),
        description="",
        extra={
            "ref_number": str(item.get("refNumber") or "").strip(),
            "posting_id": posting_id,
        },
    )


def parse_smartrecruiters_detail(
    payload: dict[str, Any],
    *,
    title: str = "",
) -> RawJobDetail:
    """Convert a SmartRecruiters posting detail JSON payload into a typed RawJobDetail."""
    data = payload if isinstance(payload, dict) else {}
    job_ad = data.get("jobAd") if isinstance(data.get("jobAd"), dict) else {}
    sections = job_ad.get("sections") if isinstance(job_ad.get("sections"), dict) else {}

    text_parts: list[str] = []
    html_parts: list[str] = []
    for key in _SR_SECTIONS:
        sec = sections.get(key)
        if not isinstance(sec, dict):
            continue
        raw_text = str(sec.get("text") or "").strip()
        if not raw_text:
            continue
        html_parts.append(raw_text)
        body = html_to_clean_text(raw_text, unescape=True)
        sec_title = str(sec.get("title") or "").strip()
        if body:
            text_parts.append(f"{sec_title}\n{body}".strip() if sec_title else body)

    emp_obj = data.get("typeOfEmployment") if isinstance(data.get("typeOfEmployment"), dict) else {}
    raw_emp = str(emp_obj.get("label") or emp_obj.get("id") or "").strip()
    eff_title = title or str(data.get("name") or "")

    return RawJobDetail(
        description="\n\n".join(text_parts).strip(),
        html="\n".join(html_parts),
        contract_type=normalize_smartrecruiters_contract(raw_emp, eff_title),
        posted_date=normalize_iso_date(data.get("releasedDate")),
        apply_url=str(data.get("applyUrl") or data.get("postingUrl") or "").strip(),
    )


class SmartRecruitersCompanyScraper(BaseCompanyScraper):
    """Reusable direct-company adapter for career portals backed by SmartRecruiters."""

    sr_slug: str = ""
    page_size: int = SMARTRECRUITERS_MAX_LIMIT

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
        if not self.sr_slug:
            raise ValueError(f"SmartRecruiters site '{self.meta.slug}' requires sr_slug.")

        log = log_fn or (lambda msg: print(msg))
        label = f"company:{self.meta.slug}"
        eff_limit = min(SMARTRECRUITERS_MAX_LIMIT, max(1, int(self.page_size)))

        loc_query = (
            location_override
            if location_override is not None
            else (self.meta.default_location if config.france_only else "")
        ).strip()
        country_code = _resolve_sr_country_code(loc_query)

        offset = 0
        page = 0
        first_url = build_smartrecruiters_list_url(
            self.sr_slug,
            offset=offset,
            limit=eff_limit,
            country=country_code,
        )
        payload = client.get_json(first_url)
        if not isinstance(payload, dict):
            return
        content = payload.get("content")
        if not isinstance(content, list) or not content:
            return

        try:
            total_found = int(payload.get("totalFound") or 0)
        except (TypeError, ValueError):
            total_found = 0

        page += 1
        actual_step = len(content)
        offset += actual_step
        log(
            f"[{label}] Page {page}: fetched {actual_step} listing(s) "
            f"({offset}/{total_found or '?'})."
        )

        for item in content:
            if stop_event is not None and stop_event.is_set():
                return
            listing = parse_smartrecruiters_listing(item, self.meta, sr_slug=self.sr_slug)
            if listing is not None:
                yield listing

        if total_found > 0 and offset >= total_found:
            return
        if max_pages > 0 and page >= max_pages:
            return

        if total_found > offset and config.scraper.concurrency != 1:
            offsets: list[int] = []
            off = offset
            while off < total_found:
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
                                p_url = build_smartrecruiters_list_url(
                                    self.sr_slug,
                                    offset=p_offset,
                                    limit=eff_limit,
                                    country=country_code,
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
                                p_content = (
                                    p_payload.get("content")
                                    if isinstance(p_payload, dict)
                                    else None
                                )
                                if isinstance(p_content, list) and p_content:
                                    with lock:
                                        page_results[p_num] = p_content
                                    log(
                                        f"[{label}] Page {p_num}: fetched {len(p_content)} listing(s) "
                                        f"({min(p_offset + len(p_content), total_found)}/{total_found})."
                                    )

                    with ThreadPoolExecutor(max_workers=page_workers) as ex:
                        futs = [ex.submit(_page_worker) for _ in range(page_workers)]
                        for fut in futs:
                            fut.result()

                    for p_num in sorted(page_results):
                        for item in page_results[p_num]:
                            if stop_event is not None and stop_event.is_set():
                                return
                            listing = parse_smartrecruiters_listing(
                                item, self.meta, sr_slug=self.sr_slug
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

            list_url = build_smartrecruiters_list_url(
                self.sr_slug,
                offset=offset,
                limit=eff_limit,
                country=country_code,
            )
            payload = client.get_json(list_url)
            if not isinstance(payload, dict):
                return
            content = payload.get("content")
            if not isinstance(content, list) or not content:
                return

            page += 1
            offset += len(content)
            log(
                f"[{label}] Page {page}: fetched {len(content)} listing(s) "
                f"({offset}/{total_found or '?'})."
            )

            for item in content:
                if stop_event is not None and stop_event.is_set():
                    return
                listing = parse_smartrecruiters_listing(item, self.meta, sr_slug=self.sr_slug)
                if listing is not None:
                    yield listing

            if total_found > 0 and offset >= total_found:
                return

    def fetch_detail(
        self,
        client: ScraplingHttpClient,
        listing: RawListing,
        config: SearchConfig,
    ) -> Optional[RawJobDetail]:
        detail_url = build_smartrecruiters_detail_url(self.sr_slug, listing.external_id)
        payload = client.get_json(detail_url)
        return parse_smartrecruiters_detail(payload, title=listing.title)
