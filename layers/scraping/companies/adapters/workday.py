"""Reusable Workday CXS career-portal adapter (e.g. Aptiv / aptiv.wd5.myworkdayjobs.com)."""

from __future__ import annotations

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any, Callable, Iterator, Optional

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

WORKDAY_MAX_LIMIT = 20

_MULTI_LOCATION_RE = re.compile(r"^\d+\s+locations?$", re.IGNORECASE)
_POSTED_DAYS_AGO_RE = re.compile(r"posted\s+(\d+)\s+days?\s+ago", re.IGNORECASE)
_PATH_LOC_RE = re.compile(r"^/job/([^/]+)/", re.IGNORECASE)
_PATH_ID_RE = re.compile(r"_([A-Za-z0-9-]+)$")


def build_workday_list_url(base_url: str, tenant: str, site: str) -> str:
    """Build the Workday CXS job listings POST endpoint URL."""
    root = (base_url or "").rstrip("/")
    t = (tenant or "").strip("/")
    s = (site or "").strip("/")
    return f"{root}/wday/cxs/{t}/{s}/jobs"


def build_workday_detail_url(
    base_url: str, tenant: str, site: str, external_path: str
) -> str:
    """Build the Workday CXS single-job detail GET endpoint URL."""
    root = (base_url or "").rstrip("/")
    t = (tenant or "").strip("/")
    s = (site or "").strip("/")
    path = "/" + (external_path or "").lstrip("/")
    return f"{root}/wday/cxs/{t}/{s}{path}"


def build_workday_public_url(base_url: str, site: str, external_path: str) -> str:
    """Build the public human-facing Workday job posting URL."""
    root = (base_url or "").rstrip("/")
    s = (site or "").strip("/")
    path = "/" + (external_path or "").lstrip("/")
    return f"{root}/{s}{path}"


def build_workday_search_payload(
    *,
    offset: int = 0,
    limit: int = WORKDAY_MAX_LIMIT,
    search_text: str = "",
    applied_facets: Optional[dict[str, list[str]]] = None,
) -> dict[str, Any]:
    """Build a Workday CXS `/jobs` request body, clamping `limit` to Workday's cap of 20."""
    clamped_limit = min(WORKDAY_MAX_LIMIT, max(1, int(limit)))
    return {
        "appliedFacets": dict(applied_facets or {}),
        "limit": clamped_limit,
        "offset": max(0, int(offset)),
        "searchText": search_text,
    }


def parse_workday_posted_on(raw: str, *, today: Optional[date] = None) -> str:
    """Convert Workday relative `postedOn` strings into ISO YYYY-MM-DD when exact."""
    text = (raw or "").strip()
    if not text:
        return ""
    low = text.lower()
    ref = today or date.today()
    if "posted today" in low or low == "today":
        return ref.isoformat()
    if "posted yesterday" in low or low == "yesterday":
        return (ref - timedelta(days=1)).isoformat()
    if "+" in low:
        return ""
    m = _POSTED_DAYS_AGO_RE.search(low)
    if m:
        return (ref - timedelta(days=int(m.group(1)))).isoformat()
    return ""


def _flatten_facet_groups(facets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flatten top-level Workday facets and 1-level nested facet groups (e.g. locationHierarchy)."""
    flat: list[dict[str, Any]] = []
    for facet in facets or []:
        if not isinstance(facet, dict):
            continue
        vals = facet.get("values")
        if not isinstance(vals, list):
            continue
        direct_items = [v for v in vals if isinstance(v, dict) and "values" not in v]
        nested_groups = [v for v in vals if isinstance(v, dict) and isinstance(v.get("values"), list)]
        if direct_items:
            flat.append(
                {
                    "facetParameter": str(facet.get("facetParameter") or "").strip(),
                    "descriptor": str(facet.get("descriptor") or "").strip(),
                    "values": direct_items,
                }
            )
        for group in nested_groups:
            g_param = str(group.get("facetParameter") or facet.get("facetParameter") or "").strip()
            g_desc = str(group.get("descriptor") or facet.get("descriptor") or "").strip()
            g_vals = [v for v in group.get("values", []) if isinstance(v, dict)]
            if g_param and g_vals:
                flat.append(
                    {
                        "facetParameter": g_param,
                        "descriptor": g_desc,
                        "values": g_vals,
                    }
                )
    return flat


def _norm_text(value: str) -> str:
    return " ".join(fold_accents((value or "").strip().lower()).split())


def resolve_workday_location_facet(
    facets: list[dict[str, Any]],
    target_location: str,
) -> tuple[str, dict[str, list[str]]]:
    """Dynamically resolve a Workday country/location facet ID without hardcoded UUIDs.

    Returns `(status, applied_facets)` where status is:
    - `"matched"`: found matching facet ID(s)
    - `"no_match"`: tenant exposes country/location facets, none matched `target_location`
    - `"fallback_search"`: tenant exposes no country/location facets at all
    """
    target = _norm_text(target_location)
    if not target:
        return "fallback_search", {}

    groups = _flatten_facet_groups(facets)
    country_groups: list[dict[str, Any]] = []
    location_groups: list[dict[str, Any]] = []

    for g in groups:
        p_low = g["facetParameter"].lower()
        d_low = g["descriptor"].lower()
        if p_low in {"country", "locationcountry"} or "country" in p_low or "country" in d_low:
            country_groups.append(g)
        elif "location" in p_low or "location" in d_low:
            location_groups.append(g)

    # Step A: Exact match on country facets.
    for g in country_groups:
        param = g["facetParameter"]
        if not param:
            continue
        for item in g["values"]:
            fid = str(item.get("id") or "").strip()
            desc = _norm_text(str(item.get("descriptor") or ""))
            if fid and desc == target:
                return "matched", {param: [fid]}

    # Step B: Exact or token/substring match on location facets.
    target_tokens = set(re.findall(r"[a-z0-9]+", target))
    for g in location_groups:
        param = g["facetParameter"]
        if not param:
            continue
        matched_ids: list[str] = []
        for item in g["values"]:
            fid = str(item.get("id") or "").strip()
            desc = _norm_text(str(item.get("descriptor") or ""))
            if not fid or not desc:
                continue
            desc_tokens = set(re.findall(r"[a-z0-9]+", desc))
            if desc == target or target in desc or (target_tokens and target_tokens.issubset(desc_tokens)):
                matched_ids.append(fid)
        if matched_ids:
            return "matched", {param: matched_ids}

    # Step C/D: Distinguish empty-match vs missing-facets.
    if country_groups or location_groups:
        return "no_match", {}
    return "fallback_search", {}


def _extract_location_from_external_path(external_path: str) -> str:
    m = _PATH_LOC_RE.match((external_path or "").strip())
    if not m:
        return ""
    slug = m.group(1).strip().replace("-", " ")
    return " ".join(slug.split())


def parse_workday_listing(
    posting: dict[str, Any],
    meta: CompanyMeta,
    *,
    site: str,
    applied_location: str = "",
) -> Optional[RawListing]:
    """Convert one Workday CXS `jobPostings` item into a typed RawListing.

    Leaves `description=""` so `BaseCompanyScraper.scrape_company` always fetches
    the full HTML description and exact `startDate` via `fetch_detail`.
    """
    if not isinstance(posting, dict):
        return None
    title = str(posting.get("title") or "").strip()
    external_path = str(posting.get("externalPath") or "").strip()
    if not title or not external_path:
        return None

    bullets = posting.get("bulletFields")
    external_id = ""
    if isinstance(bullets, list):
        for b in bullets:
            val = str(b or "").strip()
            if val:
                external_id = val
                break
    if not external_id:
        m_id = _PATH_ID_RE.search(external_path)
        external_id = m_id.group(1) if m_id else external_path.strip("/")

    clean_url = canonicalize_url(build_workday_public_url(meta.base_url, site, external_path))
    if not clean_url:
        return None

    loc_text = str(posting.get("locationsText") or "").strip()
    if _MULTI_LOCATION_RE.match(loc_text):
        fallback_loc = _extract_location_from_external_path(external_path) or applied_location.strip()
        location = fallback_loc
        all_locations: tuple[str, ...] = (applied_location.strip(),) if applied_location.strip() else ()
    else:
        location = loc_text
        all_locations = ()

    posted_on = str(posting.get("postedOn") or "").strip()
    return RawListing(
        external_id=external_id,
        title=title,
        url=clean_url,
        location=location,
        all_locations=all_locations,
        posted_date=parse_workday_posted_on(posted_on),
        description="",
        extra={
            "external_path": external_path,
            "posted_on": posted_on,
        },
    )


def parse_workday_detail(payload: dict[str, Any]) -> RawJobDetail:
    """Convert a Workday CXS single-job detail JSON payload into a typed RawJobDetail."""
    info: dict[str, Any] = {}
    if isinstance(payload, dict):
        nested = payload.get("jobPostingInfo")
        info = nested if isinstance(nested, dict) else payload

    raw_html = str(info.get("jobDescription") or "")
    posted_date = normalize_iso_date(info.get("startDate"))
    if not posted_date:
        posted_date = parse_workday_posted_on(str(info.get("postedOn") or ""))

    return RawJobDetail(
        description=html_to_clean_text(raw_html, unescape=True),
        html=raw_html,
        location=str(info.get("location") or "").strip(),
        posted_date=posted_date,
        apply_url=str(info.get("externalUrl") or "").strip(),
        work_mode=str(info.get("remoteType") or "").strip(),
    )


class WorkdayCompanyScraper(BaseCompanyScraper):
    """Reusable adapter for any company career site hosted on Workday CXS."""

    tenant: str = ""
    site: str = ""
    page_size: int = WORKDAY_MAX_LIMIT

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
            raise ValueError(f"Workday site '{self.meta.slug}' requires meta.base_url.")
        if not self.tenant:
            raise ValueError(f"Workday site '{self.meta.slug}' requires tenant.")
        if not self.site:
            raise ValueError(f"Workday site '{self.meta.slug}' requires site.")

        log = log_fn or (lambda msg: print(msg))
        label = f"company:{self.meta.slug}"
        list_url = build_workday_list_url(self.meta.base_url, self.tenant, self.site)
        eff_limit = min(WORKDAY_MAX_LIMIT, max(1, int(self.page_size)))

        loc_query = (
            location_override
            if location_override is not None
            else (self.meta.default_location if config.france_only else "")
        ).strip()
        search_text = (keyword_override or "").strip()
        applied_facets: dict[str, list[str]] = {}

        if loc_query:
            probe = client.post_json(
                list_url,
                json_body=build_workday_search_payload(
                    offset=0,
                    limit=1,
                    search_text="",
                    applied_facets={},
                ),
            )
            facets = probe.get("facets") if isinstance(probe, dict) else []
            status, resolved = resolve_workday_location_facet(
                facets if isinstance(facets, list) else [],
                loc_query,
            )
            if status == "matched":
                applied_facets = resolved
            elif status == "no_match":
                log(f"[{label}] No open listings matched location facet '{loc_query}'.")
                return
            elif status == "fallback_search" and not search_text:
                search_text = loc_query

        offset = 0
        page = 0
        payload = client.post_json(
            list_url,
            json_body=build_workday_search_payload(
                offset=offset,
                limit=eff_limit,
                search_text=search_text,
                applied_facets=applied_facets,
            ),
        )
        if not isinstance(payload, dict):
            return
        postings = payload.get("jobPostings")
        if not isinstance(postings, list) or not postings:
            return

        # Workday returns `total: 0` on offset > 0, so capture total_count from page 1 only.
        try:
            total_count = int(payload.get("total") or 0)
        except (TypeError, ValueError):
            total_count = 0

        page += 1
        actual_step = len(postings)
        offset += actual_step
        log(
            f"[{label}] Page {page}: fetched {actual_step} listing(s) "
            f"({offset}/{total_count or '?'})."
        )

        for posting in postings:
            if stop_event is not None and stop_event.is_set():
                return
            listing = parse_workday_listing(
                posting, self.meta, site=self.site, applied_location=loc_query
            )
            if listing is not None:
                yield listing

        if total_count > 0 and offset >= total_count:
            return
        if max_pages > 0 and page >= max_pages:
            return

        # Parallel fan-out when total_count is known and >= 2 pages remain.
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
                                p_body = build_workday_search_payload(
                                    offset=p_offset,
                                    limit=eff_limit,
                                    search_text=search_text,
                                    applied_facets=applied_facets,
                                )
                                try:
                                    p_payload = worker_client.post_json(list_url, json_body=p_body)
                                except ScrapingCancelledError:
                                    return
                                except (HumanInterventionRequiredError, NetworkOfflineError) as exc:
                                    with lock:
                                        if not blocker:
                                            blocker.append(exc)
                                        local_stop.set()
                                    return
                                p_postings = (
                                    p_payload.get("jobPostings")
                                    if isinstance(p_payload, dict)
                                    else None
                                )
                                if isinstance(p_postings, list) and p_postings:
                                    with lock:
                                        page_results[p_num] = p_postings
                                    log(
                                        f"[{label}] Page {p_num}: fetched {len(p_postings)} listing(s) "
                                        f"({min(p_offset + len(p_postings), total_count)}/{total_count})."
                                    )

                    with ThreadPoolExecutor(max_workers=page_workers) as ex:
                        futs = [ex.submit(_page_worker) for _ in range(page_workers)]
                        for fut in futs:
                            fut.result()

                    for p_num in sorted(page_results):
                        for posting in page_results[p_num]:
                            if stop_event is not None and stop_event.is_set():
                                return
                            listing = parse_workday_listing(
                                posting,
                                self.meta,
                                site=self.site,
                                applied_location=loc_query,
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

            payload = client.post_json(
                list_url,
                json_body=build_workday_search_payload(
                    offset=offset,
                    limit=eff_limit,
                    search_text=search_text,
                    applied_facets=applied_facets,
                ),
            )
            if not isinstance(payload, dict):
                return
            postings = payload.get("jobPostings")
            if not isinstance(postings, list) or not postings:
                return

            page += 1
            offset += len(postings)
            log(
                f"[{label}] Page {page}: fetched {len(postings)} listing(s) "
                f"({offset}/{total_count or '?'})."
            )

            for posting in postings:
                if stop_event is not None and stop_event.is_set():
                    return
                listing = parse_workday_listing(
                    posting, self.meta, site=self.site, applied_location=loc_query
                )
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
        external_path = str(listing.extra.get("external_path") or "").strip()
        if not external_path:
            return None
        detail_url = build_workday_detail_url(
            self.meta.base_url,
            self.tenant,
            self.site,
            external_path,
        )
        payload = client.get_json(detail_url)
        return parse_workday_detail(payload)
