"""Reusable Eightfold AI career-portal adapter (e.g. Forvia / jobs.faurecia.com)."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterator, Optional
from urllib.parse import quote, urlencode

from layers.scraping.utils.concurrency import compute_concurrency_plan
from layers.scraping.utils.dedup import canonicalize_url
from shared.models import SearchConfig
from layers.scraping.base import (
    HumanInterventionRequiredError,
    ScraplingHttpClient,
    ScrapingCancelledError,
    html_to_clean_text,
    normalize_iso_date,
)
from layers.scraping.companies.base import BaseCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawJobDetail, RawListing


def build_eightfold_list_url(
    base_url: str,
    domain: str,
    *,
    start: int = 0,
    num: int = 10,
    location: str = "",
) -> str:
    """Build the Eightfold public listings API URL."""
    root = base_url.rstrip("/")
    params: dict[str, Any] = {
        "domain": domain,
        "start": max(0, int(start)),
        "num": max(1, int(num)),
    }
    loc = (location or "").strip()
    if loc:
        params["location"] = loc
    return f"{root}/api/apply/v2/jobs?{urlencode(params)}"


def build_eightfold_detail_url(base_url: str, domain: str, job_id: str | int) -> str:
    """Build the Eightfold public single-position detail API URL."""
    root = base_url.rstrip("/")
    encoded_id = quote(str(job_id).strip(), safe="")
    return f"{root}/api/apply/v2/jobs/{encoded_id}?{urlencode({'domain': domain})}"


def parse_eightfold_listing(pos: dict[str, Any], meta: CompanyMeta) -> Optional[RawListing]:
    """Convert one Eightfold position JSON object into a typed RawListing."""
    if not isinstance(pos, dict):
        return None
    external_id = str(pos.get("id") or "").strip()
    title = str(pos.get("name") or pos.get("posting_name") or "").strip()
    if not external_id or not title:
        return None

    root = (meta.base_url or meta.careers_url).rstrip("/")
    raw_url = str(pos.get("canonicalPositionUrl") or "").strip()
    if not raw_url and root:
        raw_url = f"{root}/careers/job/{external_id}"
    clean_url = canonicalize_url(raw_url)
    if not clean_url:
        return None

    raw_locations = pos.get("locations")
    all_locs = (
        tuple(str(loc).strip() for loc in raw_locations if str(loc).strip())
        if isinstance(raw_locations, list)
        else ()
    )
    ats_job_id = str(pos.get("ats_job_id") or pos.get("display_job_id") or "").strip()

    return RawListing(
        external_id=external_id,
        title=title,
        url=clean_url,
        location=str(pos.get("location") or "").strip(),
        all_locations=all_locs,
        posted_date=normalize_iso_date(pos.get("t_create") or pos.get("t_update")),
        department=str(pos.get("department") or "").strip(),
        business_unit=str(pos.get("business_unit") or "").strip(),
        work_mode=str(pos.get("work_location_option") or "").strip(),
        description=html_to_clean_text(str(pos.get("job_description") or ""), unescape=True),
        apply_url=str(pos.get("apply_redirect_url") or "").strip(),
        extra={"ats_job_id": ats_job_id} if ats_job_id else {},
    )


def parse_eightfold_detail(payload: dict[str, Any]) -> RawJobDetail:
    """Convert an Eightfold detail API JSON payload into a typed RawJobDetail."""
    data = payload if isinstance(payload, dict) else {}
    raw_html = str(data.get("job_description") or "")
    return RawJobDetail(
        description=html_to_clean_text(raw_html, unescape=True),
        html=raw_html,
        location=str(data.get("location") or "").strip(),
        posted_date=normalize_iso_date(data.get("t_create") or data.get("t_update")),
        apply_url=str(data.get("apply_redirect_url") or "").strip(),
        work_mode=str(data.get("work_location_option") or "").strip(),
    )


class EightfoldCompanyScraper(BaseCompanyScraper):
    """Reusable adapter for any company career site hosted on Eightfold AI."""

    page_size: int = 10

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
            raise ValueError(f"Eightfold site '{self.meta.slug}' requires meta.base_url.")
        if not self.meta.domain:
            raise ValueError(f"Eightfold site '{self.meta.slug}' requires meta.domain.")

        log = log_fn or (lambda msg: print(msg))
        label = f"company:{self.meta.slug}"
        loc_query = (
            location_override
            if location_override is not None
            else (self.meta.default_location if config.france_only else "")
        ).strip()

        start = 0
        page = 0
        list_url = build_eightfold_list_url(
            self.meta.base_url,
            self.meta.domain,
            start=start,
            num=self.page_size,
            location=loc_query,
        )
        payload = client.get_json(list_url)
        if not isinstance(payload, dict):
            return
        positions = payload.get("positions")
        if not isinstance(positions, list) or not positions:
            return

        try:
            total_count = int(payload.get("count") or 0)
        except (TypeError, ValueError):
            total_count = 0

        page += 1
        actual_step = len(positions)
        start += actual_step
        log(
            f"[{label}] Page {page}: fetched {actual_step} listing(s) "
            f"({start}/{total_count or '?'})."
        )

        for pos in positions:
            if stop_event is not None and stop_event.is_set():
                return
            listing = parse_eightfold_listing(pos, self.meta)
            if listing is not None:
                yield listing

        if total_count > 0 and start >= total_count:
            return
        if max_pages > 0 and page >= max_pages:
            return

        # Parallel fan-out for remaining pages when total_count is known and >= 2 pages remain.
        if total_count > start and config.scraper.concurrency != 1:
            offsets: list[int] = []
            off = start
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
                    blocker: list[HumanInterventionRequiredError] = []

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
                                p_url = build_eightfold_list_url(
                                    self.meta.base_url,
                                    self.meta.domain,
                                    start=p_start,
                                    num=self.page_size,
                                    location=loc_query,
                                )
                                try:
                                    p_payload = worker_client.get_json(p_url)
                                except ScrapingCancelledError:
                                    return
                                except HumanInterventionRequiredError as exc:
                                    with lock:
                                        if not blocker:
                                            blocker.append(exc)
                                        local_stop.set()
                                    return
                                p_positions = (
                                    p_payload.get("positions")
                                    if isinstance(p_payload, dict)
                                    else None
                                )
                                if isinstance(p_positions, list) and p_positions:
                                    with lock:
                                        page_results[p_num] = p_positions
                                    log(
                                        f"[{label}] Page {p_num}: fetched {len(p_positions)} listing(s) "
                                        f"({min(p_start + len(p_positions), total_count)}/{total_count})."
                                    )

                    with ThreadPoolExecutor(max_workers=page_workers) as ex:
                        futs = [ex.submit(_page_worker) for _ in range(page_workers)]
                        for fut in futs:
                            fut.result()

                    for p_num in sorted(page_results):
                        for pos in page_results[p_num]:
                            if stop_event is not None and stop_event.is_set():
                                return
                            listing = parse_eightfold_listing(pos, self.meta)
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

            list_url = build_eightfold_list_url(
                self.meta.base_url,
                self.meta.domain,
                start=start,
                num=self.page_size,
                location=loc_query,
            )
            payload = client.get_json(list_url)
            if not isinstance(payload, dict):
                return
            positions = payload.get("positions")
            if not isinstance(positions, list) or not positions:
                return

            try:
                total_count = int(payload.get("count") or 0)
            except (TypeError, ValueError):
                total_count = 0

            page += 1
            # Eightfold caps responses (commonly at 10) even when a larger `num` is requested.
            start += len(positions)
            log(
                f"[{label}] Page {page}: fetched {len(positions)} listing(s) "
                f"({start}/{total_count or '?'})."
            )

            for pos in positions:
                if stop_event is not None and stop_event.is_set():
                    return
                listing = parse_eightfold_listing(pos, self.meta)
                if listing is not None:
                    yield listing

            if total_count > 0 and start >= total_count:
                return

    def fetch_detail(
        self,
        client: ScraplingHttpClient,
        listing: RawListing,
        config: SearchConfig,
    ) -> Optional[RawJobDetail]:
        detail_url = build_eightfold_detail_url(
            self.meta.base_url,
            self.meta.domain,
            listing.external_id,
        )
        payload = client.get_json(detail_url)
        return parse_eightfold_detail(payload)
