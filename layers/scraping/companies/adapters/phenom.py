"""Reusable Phenom People career-portal adapter (e.g. Orange / orange.jobs)."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterator, Optional
from urllib.parse import quote

from layers.scraping.utils.concurrency import compute_concurrency_plan
from layers.scraping.utils.dedup import canonicalize_url
from layers.scraping.utils.geo import fold_accents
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

_DEFAULT_SEARCH_FIELDS: tuple[str, ...] = (
    "country",
    "city",
    "contractType",
    "companyName",
    "workModel",
    "category",
    "hiringType",
)

_UNSPECIFIED_TOKENS = {
    "non specifie",
    "not specified",
    "unspecified",
    "n/a",
}

_CONTRACT_MAP: dict[str, str] = {
    "cdi": "CDI",
    "permanent": "CDI",
    "regular": "CDI",
    "full time permanent": "CDI",
    "cdd": "CDD",
    "fixed term": "CDD",
    "fixed-term": "CDD",
    "temporary": "CDD",
    "stage": "Stage",
    "intern": "Stage",
    "internship": "Stage",
    "alternance": "Alternance",
    "apprentissage": "Alternance",
    "apprentice": "Alternance",
    "apprenticeship": "Alternance",
    "vie": "VIE",
    "freelance": "Freelance",
    "contractor": "Freelance",
    "autre": "",
    "other": "",
    "non specifie": "",
    "not specified": "",
}


def build_phenom_widgets_url(base_url: str, widget_path: str = "/widgets") -> str:
    """Build the Phenom People JSON widgets endpoint URL."""
    root = (base_url or "").rstrip("/")
    path = "/" + (widget_path or "/widgets").lstrip("/")
    return f"{root}{path}"


def build_phenom_search_payload(
    *,
    lang: str,
    country: str,
    from_offset: int = 0,
    size: int = 50,
    keywords: str = "",
    selected_fields: Optional[dict[str, list[str]]] = None,
    site_type: str = "external",
    page_id: str = "page11",
    all_fields: tuple[str, ...] = _DEFAULT_SEARCH_FIELDS,
) -> dict[str, Any]:
    """Build the verified Phenom `/widgets` `refineSearch` JSON request body."""
    return {
        "lang": lang,
        "deviceType": "desktop",
        "country": country,
        "pageName": "search-results",
        "ddoKey": "refineSearch",
        "sortBy": "",
        "subsearch": "",
        "from": max(0, int(from_offset)),
        "jobs": True,
        "counts": True,
        "all_fields": list(all_fields),
        "size": max(1, int(size)),
        "clearAll": False,
        "jdsource": "facets",
        "isSliderEnable": False,
        "pageId": page_id,
        "siteType": site_type,
        "keywords": keywords,
        "global": True,
        "selected_fields": dict(selected_fields or {}),
        "locationData": {},
    }


def build_phenom_detail_payload(
    *,
    lang: str,
    country: str,
    job_seq_no: str,
    site_type: str = "external",
) -> dict[str, Any]:
    """Build the verified Phenom `/widgets` `jobDetail` JSON request body."""
    return {
        "lang": lang,
        "deviceType": "desktop",
        "country": country,
        "pageName": "job",
        "ddoKey": "jobDetail",
        "jobSeqNo": str(job_seq_no).strip(),
        "siteType": site_type,
    }


def normalize_phenom_contract(raw_contract: str) -> str:
    """Normalize Phenom contract labels into canonical pipeline values."""
    raw = (raw_contract or "").strip()
    if not raw:
        return ""
    key = " ".join(fold_accents(raw.lower()).split())
    if key in _CONTRACT_MAP:
        return _CONTRACT_MAP[key]
    return raw


def _is_unspecified(value: str) -> bool:
    norm = " ".join(fold_accents((value or "").strip().lower()).split())
    return not norm or norm in _UNSPECIFIED_TOKENS


def parse_phenom_listing(
    job: dict[str, Any],
    meta: CompanyMeta,
    *,
    job_url_prefix: str = "",
) -> Optional[RawListing]:
    """Convert one Phenom `refineSearch` job JSON object into a typed RawListing.

    Intentionally leaves `description=""` so `BaseCompanyScraper.scrape_company`
    fetches the full job description via `fetch_detail` instead of treating the
    short `descriptionTeaser` as a complete description.
    """
    if not isinstance(job, dict):
        return None

    job_id = str(job.get("jobId") or job.get("reqId") or job.get("jobSeqNo") or "").strip()
    job_seq_no = str(job.get("jobSeqNo") or "").strip()
    title = str(job.get("title") or "").strip()
    if not job_id or not title:
        return None

    prefix = (job_url_prefix or f"{(meta.base_url or meta.careers_url).rstrip('/')}/job").rstrip("/")
    raw_url = f"{prefix}/{quote(job_id, safe='')}"
    clean_url = canonicalize_url(raw_url)
    if not clean_url:
        return None

    location = str(job.get("location") or job.get("cityStateCountry") or "").strip()
    if not location:
        parts = [
            str(job.get(k) or "").strip()
            for k in ("city", "state", "country")
            if not _is_unspecified(str(job.get(k) or ""))
        ]
        location = ", ".join(parts)

    raw_multi = job.get("multi_location")
    all_locs = (
        tuple(str(loc).strip() for loc in raw_multi if str(loc).strip())
        if isinstance(raw_multi, list)
        else ()
    )

    return RawListing(
        external_id=job_id,
        title=title,
        url=clean_url,
        location=location,
        all_locations=all_locs,
        contract_type=normalize_phenom_contract(str(job.get("contractType") or "")),
        posted_date=normalize_iso_date(job.get("postedDate") or job.get("dateCreated")),
        department=str(job.get("category") or "").strip(),
        business_unit=str(job.get("company") or job.get("companyName") or "").strip(),
        work_mode=str(job.get("workModel") or "").strip(),
        description="",
        apply_url=str(job.get("applyUrl") or "").strip(),
        extra={
            "job_seq_no": job_seq_no,
            "req_id": str(job.get("reqId") or "").strip(),
            "external_apply": bool(job.get("externalApply")),
        },
    )


def parse_phenom_detail(payload: dict[str, Any]) -> RawJobDetail:
    """Convert a Phenom `jobDetail` API JSON payload into a typed RawJobDetail."""
    job: dict[str, Any] = {}
    if isinstance(payload, dict):
        nested = (payload.get("jobDetail") or {}).get("data")
        if isinstance(nested, dict) and isinstance(nested.get("job"), dict):
            job = nested["job"]
        else:
            job = payload

    raw_html = str(job.get("description") or "")
    return RawJobDetail(
        description=html_to_clean_text(raw_html, unescape=True),
        html=raw_html,
        contract_type=normalize_phenom_contract(str(job.get("contractType") or "")),
        location=str(job.get("location") or job.get("cityStateCountry") or "").strip(),
        posted_date=normalize_iso_date(job.get("postedDate") or job.get("dateCreated")),
        apply_url=str(job.get("applyUrl") or "").strip(),
        work_mode=str(job.get("workModel") or "").strip(),
    )


class PhenomCompanyScraper(BaseCompanyScraper):
    """Reusable adapter for any company career site hosted on Phenom People."""

    page_size: int = 50
    locale: str = "en_us"
    country_code: str = "us"
    site_type: str = "external"
    search_page_id: str = "page11"
    widget_path: str = "/widgets"
    job_url_prefix: str = ""
    country_facet_field: str = "country"
    country_facet_uppercase: bool = False

    def _resolve_job_url_prefix(self) -> str:
        if self.job_url_prefix:
            return self.job_url_prefix
        lang_short = self.locale.split("_", 1)[0]
        return f"{self.meta.base_url.rstrip('/')}/{self.country_code}/{lang_short}/job"

    def build_location_selected_fields(self, location: str) -> dict[str, list[str]]:
        loc = (location or "").strip()
        if not loc:
            return {}
        value = loc.upper() if self.country_facet_uppercase else loc
        return {self.country_facet_field: [value]}

    def detect_easy_apply(
        self,
        listing: RawListing,
        detail: Optional[RawJobDetail],
        extracted_easy_apply: str,
    ) -> str:
        base_result = super().detect_easy_apply(listing, detail, extracted_easy_apply)
        if base_result == "No":
            return "No"
        if listing.extra.get("external_apply") is True:
            return "No"
        return base_result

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
            raise ValueError(f"Phenom site '{self.meta.slug}' requires meta.base_url.")

        log = log_fn or (lambda msg: print(msg))
        label = f"company:{self.meta.slug}"
        widgets_url = build_phenom_widgets_url(self.meta.base_url, self.widget_path)
        url_prefix = self._resolve_job_url_prefix()

        loc_query = (
            location_override
            if location_override is not None
            else (self.meta.default_location if config.france_only else "")
        ).strip()
        selected_fields = self.build_location_selected_fields(loc_query)

        offset = 0
        page = 0
        first_payload = build_phenom_search_payload(
            lang=self.locale,
            country=self.country_code,
            from_offset=offset,
            size=self.page_size,
            keywords=(keyword_override or "").strip(),
            selected_fields=selected_fields,
            site_type=self.site_type,
            page_id=self.search_page_id,
        )
        payload = client.post_json(widgets_url, json_body=first_payload)
        if not isinstance(payload, dict):
            return
        rs = payload.get("refineSearch") or {}
        jobs = (rs.get("data") or {}).get("jobs")
        if not isinstance(jobs, list) or not jobs:
            return

        try:
            total_hits = int(rs.get("totalHits") or 0)
        except (TypeError, ValueError):
            total_hits = 0

        page += 1
        actual_step = len(jobs)
        offset += actual_step
        log(
            f"[{label}] Page {page}: fetched {actual_step} listing(s) "
            f"({offset}/{total_hits or '?'})."
        )

        for job in jobs:
            if stop_event is not None and stop_event.is_set():
                return
            listing = parse_phenom_listing(job, self.meta, job_url_prefix=url_prefix)
            if listing is not None:
                yield listing

        if total_hits > 0 and offset >= total_hits:
            return
        if max_pages > 0 and page >= max_pages:
            return

        # Parallel fan-out for remaining pages when total_hits is known and >= 2 pages remain.
        if total_hits > offset and config.scraper.concurrency != 1:
            offsets: list[int] = []
            off = offset
            while off < total_hits:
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
                                p_body = build_phenom_search_payload(
                                    lang=self.locale,
                                    country=self.country_code,
                                    from_offset=p_offset,
                                    size=self.page_size,
                                    keywords=(keyword_override or "").strip(),
                                    selected_fields=selected_fields,
                                    site_type=self.site_type,
                                    page_id=self.search_page_id,
                                )
                                try:
                                    p_payload = worker_client.post_json(widgets_url, json_body=p_body)
                                except ScrapingCancelledError:
                                    return
                                except (HumanInterventionRequiredError, NetworkOfflineError) as exc:
                                    with lock:
                                        if not blocker:
                                            blocker.append(exc)
                                        local_stop.set()
                                    return
                                p_rs = p_payload.get("refineSearch") if isinstance(p_payload, dict) else None
                                p_jobs = ((p_rs or {}).get("data") or {}).get("jobs") if isinstance(p_rs, dict) else None
                                if isinstance(p_jobs, list) and p_jobs:
                                    with lock:
                                        page_results[p_num] = p_jobs
                                    log(
                                        f"[{label}] Page {p_num}: fetched {len(p_jobs)} listing(s) "
                                        f"({min(p_offset + len(p_jobs), total_hits)}/{total_hits})."
                                    )

                    with ThreadPoolExecutor(max_workers=page_workers) as ex:
                        futs = [ex.submit(_page_worker) for _ in range(page_workers)]
                        for fut in futs:
                            fut.result()

                    for p_num in sorted(page_results):
                        for job in page_results[p_num]:
                            if stop_event is not None and stop_event.is_set():
                                return
                            listing = parse_phenom_listing(job, self.meta, job_url_prefix=url_prefix)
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

            req_body = build_phenom_search_payload(
                lang=self.locale,
                country=self.country_code,
                from_offset=offset,
                size=self.page_size,
                keywords=(keyword_override or "").strip(),
                selected_fields=selected_fields,
                site_type=self.site_type,
                page_id=self.search_page_id,
            )
            payload = client.post_json(widgets_url, json_body=req_body)
            if not isinstance(payload, dict):
                return
            rs = payload.get("refineSearch") or {}
            jobs = (rs.get("data") or {}).get("jobs")
            if not isinstance(jobs, list) or not jobs:
                return

            try:
                total_hits = int(rs.get("totalHits") or 0)
            except (TypeError, ValueError):
                total_hits = 0

            page += 1
            offset += len(jobs)
            log(
                f"[{label}] Page {page}: fetched {len(jobs)} listing(s) "
                f"({offset}/{total_hits or '?'})."
            )

            for job in jobs:
                if stop_event is not None and stop_event.is_set():
                    return
                listing = parse_phenom_listing(job, self.meta, job_url_prefix=url_prefix)
                if listing is not None:
                    yield listing

            if total_hits > 0 and offset >= total_hits:
                return

    def fetch_detail(
        self,
        client: ScraplingHttpClient,
        listing: RawListing,
        config: SearchConfig,
    ) -> Optional[RawJobDetail]:
        job_seq_no = str(listing.extra.get("job_seq_no") or listing.external_id).strip()
        if not job_seq_no:
            return None
        widgets_url = build_phenom_widgets_url(self.meta.base_url, self.widget_path)
        body = build_phenom_detail_payload(
            lang=self.locale,
            country=self.country_code,
            job_seq_no=job_seq_no,
            site_type=self.site_type,
        )
        payload = client.post_json(widgets_url, json_body=body)
        return parse_phenom_detail(payload)
