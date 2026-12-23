"""HelloWork scraper powered by Scrapling (FetcherSession + Selector).

Reads HelloWork search results (`recherche.html`) and individual offer detail pages
(`/fr-fr/emplois/<id>.html`) using the shared `ScraplingHttpClient` with polite delays,
transient-error retries, incremental resume-skipping, and strict detection-only
anti-bot safety.
"""

from __future__ import annotations

import queue
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode, urljoin

from scrapling.fetchers import FetcherSession
from scrapling.parser import Selector

from core.concurrency import (
    AdaptiveConcurrencyController,
    compute_concurrency_plan,
)
from core.dedup import canonicalize_url, compute_content_hash, detect_language
from core.extractor import extract_offer_metadata
from core.filters import (
    filter_detailed_offer,
    filter_listing_candidate,
    filters_from_config,
)
from core.geo import fold_accents, infer_contract_from_text
from core.models import JobOffer, JobStatus, SearchConfig
from scrapers.base import (
    BaseScraper,
    DEFAULT_BROWSER_HEADERS,
    HumanInterventionRequiredError,
    NetworkOfflineError,
    ScraplingHttpClient,
    ScrapingCancelledError,
    find_job_posting_jsonld,
    format_jsonld_location,
    html_to_clean_text,
    node_text,
    run_parallel_detail_fetch,
    run_streaming_detail_fetch,
)

_HW_JOB_ID_RE = re.compile(r"/fr-fr/emplois/(\d+)\.html", re.IGNORECASE)
_RELATIVE_DATE_RE = re.compile(
    r"il\s+y\s+a\s+(\d+)\s*(min(?:ute)?s?|h(?:eure)?s?|j(?:our)?s?|semaines?|mois)",
    re.IGNORECASE,
)
_EXP_PILL_RE = re.compile(
    r"(?:\bexp\.?\s*(?:<|≤|\d|plus|moins)|\bd[ée]butant\b|\bsans\s+exp[ée]rience\b|\bmoins\s+d['’ ]?\s*1\s*an\b)",
    re.IGNORECASE,
)
_ALLOWED_CONTRACT_QUERY_VALUES = {"CDI": "CDI", "CDD": "CDD"}
_ENTRY_LEVEL_EXP_PARAMS = ("deb", "0-1y", "2-3y")


def extract_hellowork_job_id(url: str) -> str:
    """Extract normalized HelloWork job_id ('hw-<id>') from an offer URL."""
    m = _HW_JOB_ID_RE.search(url or "")
    return f"hw-{m.group(1)}" if m else ""


def parse_relative_fr_date(text: str, now: Optional[datetime] = None) -> str:
    """Convert French relative date text ('il y a 2 jours', 'hier', etc.) into YYYY-MM-DD."""
    raw = (text or "").strip().lower()
    if not raw:
        return ""
    ref = now or datetime.now(timezone.utc)
    if "aujourd" in raw or "à l'instant" in raw or "a l'instant" in raw:
        return ref.strftime("%Y-%m-%d")
    if re.search(r"\bhier\b", raw):
        return (ref - timedelta(days=1)).strftime("%Y-%m-%d")

    m = _RELATIVE_DATE_RE.search(raw)
    if not m:
        return ""
    qty = int(m.group(1))
    unit = m.group(2).lower()
    if unit.startswith(("min", "h")):
        dt = ref - timedelta(hours=qty if unit.startswith("h") else 0)
    elif unit.startswith("j"):
        dt = ref - timedelta(days=qty)
    elif unit.startswith("semaine"):
        dt = ref - timedelta(weeks=qty)
    elif unit.startswith("mois"):
        dt = ref - timedelta(days=qty * 30)
    else:
        return ""
    return dt.strftime("%Y-%m-%d")


def build_search_url(
    base_url: str,
    keyword: str,
    contract_types: list[str],
    entry_level_only: bool,
    page: int = 1,
) -> str:
    """Build a HelloWork search URL with contract, experience, and page parameters."""
    params: list[tuple[str, str]] = []
    if keyword and keyword.strip():
        params.append(("k", keyword.strip()))

    seen_contracts: set[str] = set()
    for ct in contract_types or []:
        key = ct.strip().upper()
        if key in _ALLOWED_CONTRACT_QUERY_VALUES and key not in seen_contracts:
            params.append(("c", _ALLOWED_CONTRACT_QUERY_VALUES[key]))
            seen_contracts.add(key)

    if entry_level_only:
        for exp_val in _ENTRY_LEVEL_EXP_PARAMS:
            params.append(("e", exp_val))

    if page > 1:
        params.append(("p", str(page)))

    query = urlencode(params)
    return f"{base_url}?{query}" if query else base_url


def _extract_title_and_company_from_link(link_el: Any) -> tuple[str, str]:
    title = ""
    company = ""
    h3_list = link_el.css("h3")
    if h3_list:
        h3 = h3_list[0]
        blocks: list[str] = []
        for child in list(h3.css("p")) + list(h3.css("span")):
            txt = node_text(child)
            if txt and txt not in blocks:
                blocks.append(txt)
        if len(blocks) < 2:
            raw_text = str(
                h3.get_all_text(
                    separator="\n",
                    strip=True,
                    ignore_tags=("script", "style", "noscript", "svg"),
                )
                or ""
            )
            blocks = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
        if len(blocks) >= 2:
            title, company = blocks[0], blocks[1]
        elif len(blocks) == 1:
            title = blocks[0]

    attr_title = str((link_el.attrib or {}).get("title") or "").strip()
    if attr_title and " - " in attr_title:
        left, right = attr_title.rsplit(" - ", 1)
        if not title:
            title = left.strip()
        if not company:
            company = right.strip()
    elif attr_title and not title:
        title = attr_title

    return title.strip(), company.strip()


def parse_search_page(
    html: str,
    base_url: str = "https://www.hellowork.com",
) -> tuple[list[dict[str, str]], int]:
    """Parse a HelloWork search results HTML page into (offer_seeds, last_page)."""
    doc = Selector(html or "")
    cards = doc.css('li[data-id-storage-target="item"]')
    seeds: list[dict[str, str]] = []
    seen_ids: set[str] = set()

    for card in cards:
        title_links = card.css('a[data-cy="offerTitle"]') or card.css('a[href*="/fr-fr/emplois/"]')
        if not title_links:
            continue
        link_el = title_links[0]
        href = str((link_el.attrib or {}).get("href") or "").strip()
        if not href:
            continue

        full_url = canonicalize_url(urljoin(base_url, href))
        job_id = extract_hellowork_job_id(full_url)
        if not job_id:
            raw_id = str((card.attrib or {}).get("data-id-storage-item-id") or "").strip()
            if raw_id.isdigit():
                job_id = f"hw-{raw_id}"
        if not job_id or job_id in seen_ids:
            continue
        seen_ids.add(job_id)

        title, company = _extract_title_and_company_from_link(link_el)
        loc_els = card.css('[data-cy="localisationCard"]')
        location = node_text(loc_els[0]) if loc_els else ""
        ct_els = card.css('[data-cy="contractCard"]')
        contract_type = node_text(ct_els[0]) if ct_els else ""

        posted_date = ""
        for tag in ("div", "span", "p"):
            for node in card.css(tag):
                txt = node_text(node)
                low = txt.lower()
                if len(txt) <= 40 and (
                    low.startswith("il y a") or "aujourd" in low or re.search(r"\bhier\b", low)
                ):
                    posted_date = parse_relative_fr_date(txt)
                    if posted_date:
                        break
            if posted_date:
                break

        seeds.append(
            {
                "job_id": job_id,
                "url": full_url,
                "title": title,
                "company": company,
                "location": location,
                "contract_type": contract_type,
                "posted_date": posted_date,
            }
        )

    last_page = 1
    for btn in doc.css('button[name="p"]'):
        val = str((btn.attrib or {}).get("value") or "").strip()
        if val.isdigit():
            last_page = max(last_page, int(val))

    return seeds, last_page


def _extract_experience_hint(doc: Selector) -> str:
    """Extract the visible header experience pill (e.g., 'Exp. 1 à 3 ans', 'Débutant accepté')."""
    for li in doc.css("li"):
        txt = node_text(li)
        if txt and len(txt) <= 45 and _EXP_PILL_RE.search(txt):
            return txt
    return ""


def _extract_header_contract(doc: Selector) -> str:
    for li in doc.css("li"):
        txt = node_text(li).upper()
        if txt in ("CDI", "CDD", "STAGE", "ALTERNANCE", "INTÉRIM", "INTERIM", "FREELANCE"):
            return "INTERIM" if txt == "INTÉRIM" else txt
    return ""


def parse_detail_page(
    html: str,
    url: str,
    seed: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """Parse a HelloWork offer detail page into structured fields + metadata."""
    seed = seed or {}
    doc = Selector(html or "")
    jp = find_job_posting_jsonld(doc)

    title = str(seed.get("title") or "").strip()
    company = str(seed.get("company") or "").strip()
    location = str(seed.get("location") or "").strip()
    address_country = ""
    contract_type = str(seed.get("contract_type") or "").strip()
    posted_date = str(seed.get("posted_date") or "").strip()
    job_id = str(seed.get("job_id") or extract_hellowork_job_id(url)).strip()
    description_parts: list[str] = []

    if jp:
        if jp.get("title"):
            title = str(jp["title"]).strip()
        org = jp.get("hiringOrganization")
        if isinstance(org, dict) and org.get("name"):
            company = str(org["name"]).strip()
        elif isinstance(org, str) and org.strip():
            company = org.strip()

        jp_loc, address_country = format_jsonld_location(jp.get("jobLocation"))
        if not location and jp_loc:
            location = jp_loc

        raw_date = str(jp.get("datePosted") or "").strip()
        dm = re.match(r"(\d{4}-\d{2}-\d{2})", raw_date)
        if dm:
            posted_date = dm.group(1)

        if jp.get("description"):
            desc_text = html_to_clean_text(str(jp["description"]))
            if desc_text:
                description_parts.append(desc_text)
        if jp.get("qualifications"):
            qual_text = html_to_clean_text(str(jp["qualifications"]))
            if qual_text and qual_text not in "\n".join(description_parts):
                description_parts.append(f"Profil recherché\n{qual_text}")
        if jp.get("skills"):
            skills_raw = jp["skills"]
            skills_text = (
                ", ".join(str(s).strip() for s in skills_raw if str(s).strip())
                if isinstance(skills_raw, list)
                else html_to_clean_text(str(skills_raw))
            )
            if skills_text and skills_text.lower() not in "\n".join(description_parts).lower():
                description_parts.append(f"Compétences\n{skills_text}")

    # Prefer explicit card / header pill contract type over HelloWork's generic FULL_TIME JSON-LD.
    if not contract_type:
        contract_type = _extract_header_contract(doc)
    if not contract_type and title:
        contract_type = infer_contract_from_text(title)

    experience_hint = _extract_experience_hint(doc)

    full_description = "\n\n".join(p for p in description_parts if p).strip()
    if not full_description:
        for sel in ("article", "main", "body"):
            nodes = doc.css(sel)
            if nodes:
                raw_fallback = str(
                    nodes[0].get_all_text(
                        separator="\n",
                        strip=True,
                        ignore_tags=("script", "style", "noscript", "svg", "nav", "header", "footer"),
                    )
                    or ""
                )
                lines = [ln.strip() for ln in raw_fallback.splitlines() if ln.strip()]
                full_description = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
                if full_description:
                    break
        if not full_description:
            full_description = html_to_clean_text(html)

    if not title:
        h1_nodes = doc.css("h1")
        if h1_nodes:
            title = node_text(h1_nodes[0])

    # HelloWork hardcodes `experienceRequirements.monthsOfExperience = 12` in JSON-LD
    # across offers regardless of actual requirement. Always strip it before extraction.
    sanitized_jsonld = (
        {k: v for k, v in jp.items() if k != "experienceRequirements"}
        if isinstance(jp, dict)
        else None
    )

    extracted = extract_offer_metadata(
        description=full_description,
        title=title,
        html=html,
        source="hellowork",
        jsonld=sanitized_jsonld,
        experience_hint=experience_hint,
    )

    return {
        "job_id": job_id,
        "url": canonicalize_url(url),
        "title": title,
        "company": company,
        "location": location,
        "address_country": address_country,
        "contract_type": contract_type,
        "posted_date": posted_date,
        "description": full_description,
        "experience_hint": experience_hint,
        **extracted,
    }


def deduplicate_search_keywords(keywords: list[str]) -> list[str]:
    """Remove exact accent/case-insensitive duplicate search terms while preserving order."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in keywords:
        kw = (raw or "").strip()
        if not kw:
            continue
        norm = re.sub(r"\s+", " ", fold_accents(kw).lower()).strip()
        if norm and norm not in seen:
            seen.add(norm)
            out.append(kw)
    return out


class HelloWorkScraper(BaseScraper):
    """Fetches entry-level France job offers and full descriptions from HelloWork via Scrapling."""

    source_name = "hellowork"

    def scrape(
        self,
        config: SearchConfig,
        max_pages: Optional[int] = None,
        max_jobs: Optional[int] = None,
        keyword_override: Optional[str] = None,
        listing_only: Optional[bool] = None,
    ) -> list[JobOffer]:
        raw_pages = config.scraper.max_pages if max_pages is None else max_pages
        pages_limit = raw_pages if (raw_pages and raw_pages > 0) else 0
        raw_jobs = config.scraper.max_jobs_per_run if max_jobs is None else max_jobs
        jobs_limit = raw_jobs if (raw_jobs and raw_jobs > 0) else 0
        fetch_details = (
            (not listing_only)
            if listing_only is not None
            else bool(config.hellowork_fetch_details)
        )
        timeout_sec = max(15.0, config.scraper.timeout_ms / 1000.0)
        is_sequential = config.scraper.concurrency == 1

        active_keywords = (
            [keyword_override]
            if keyword_override
            else (deduplicate_search_keywords(config.keywords) or [""])
        )
        checkpoint = self._checkpoint
        if fetch_details and checkpoint is not None and not keyword_override:
            done_units = checkpoint.get_completed_units(self.source_name)
            before_kw = len(active_keywords)
            active_keywords = [kw for kw in active_keywords if f"kw:{kw}" not in done_units]
            skipped_kw = before_kw - len(active_keywords)
            if skipped_kw > 0:
                self._info(
                    f"[hellowork] Resuming from checkpoint — skipping {skipped_kw} already-scanned keyword(s) "
                    f"({len(active_keywords)} remaining)."
                )
        filters = filters_from_config(config)
        accepted_langs = {l.strip().lower() for l in (filters.languages_accepted or [])}

        matched_seeds: list[dict[str, str]] = []
        seen_ids: set[str] = set()
        seed_lock = threading.Lock()
        collected: list[JobOffer] = []
        detail_queue: Optional[queue.Queue[Optional[dict[str, str]]]] = None
        skipped_known_count = 0
        pending_from_checkpoint: list[dict[str, str]] = []
        if fetch_details and checkpoint is not None:
            for seed in checkpoint.load_pending_candidates(self.source_name):
                canon = canonicalize_url(str(seed.get("url") or ""))
                if not canon:
                    continue
                if self._should_skip_url(canon):
                    checkpoint.mark_candidate(self.source_name, canon, "SKIPPED")
                    continue
                jid = str(seed.get("job_id") or "")
                if jid:
                    seen_ids.add(jid)
                matched_seeds.append(seed)
                pending_from_checkpoint.append(seed)
            if pending_from_checkpoint:
                self._info(
                    f"[hellowork] Loaded {len(pending_from_checkpoint)} pending detail candidate(s) from checkpoint."
                )

        def _client_factory(profile: str = "single_host_html") -> ScraplingHttpClient:
            return ScraplingHttpClient(
                session_factory=FetcherSession,
                headers=DEFAULT_BROWSER_HEADERS,
                timeout_sec=timeout_sec,
                min_delay_sec=config.scraper.min_delay_sec,
                max_delay_sec=config.scraper.max_delay_sec,
                delay_fn=self.polite_delay,
                log_fn=self._info,
                source_label=self.source_name,
                stop_event=self._stop_event,
                rate_limiter=config.scraper.rate_limiter,
                rate_limit_profile=profile,
                network_guard=config.scraper.network_guard,
            )

        def _scan_keyword(
            http: ScraplingHttpClient,
            kw: str,
            stop_event: Optional[threading.Event] = None,
        ) -> None:
            nonlocal skipped_known_count
            page_num = 1
            last_page = 1
            completed_cleanly = True
            while True:
                if self._is_stopped() or (stop_event is not None and stop_event.is_set()):
                    completed_cleanly = False
                    break
                if pages_limit and page_num > pages_limit:
                    break
                if jobs_limit and not fetch_details:
                    with seed_lock:
                        if len(matched_seeds) >= jobs_limit * 3:
                            completed_cleanly = False
                            break
                search_url = build_search_url(
                    base_url=config.hellowork_url,
                    keyword=kw,
                    contract_types=config.contract_types,
                    entry_level_only=config.entry_level_only,
                    page=page_num,
                )
                self._info(f"[hellowork] Search page {page_num} ({kw}): {search_url}")
                try:
                    html = http.get(search_url, partial_offers=collected)
                except ScrapingCancelledError:
                    completed_cleanly = False
                    break
                except (HumanInterventionRequiredError, NetworkOfflineError):
                    completed_cleanly = False
                    raise
                except Exception as exc:
                    completed_cleanly = False
                    self._info(
                        f"[hellowork] Warning: skipping remaining pages for '{kw}' after "
                        f"repeated request failure ({exc})."
                    )
                    break

                seeds, detected_last = parse_search_page(html)
                if page_num == 1:
                    last_page = detected_last
                if not seeds:
                    break

                new_on_page = 0
                kept_on_page = 0
                for seed in seeds:
                    with seed_lock:
                        if seed["job_id"] in seen_ids:
                            continue
                        seen_ids.add(seed["job_id"])
                    new_on_page += 1

                    decision = filter_listing_candidate(
                        title=seed["title"],
                        company=seed["company"],
                        location=seed["location"],
                        contract_type=seed["contract_type"],
                        posted_date=seed["posted_date"],
                        filters=filters,
                        keyword_override=keyword_override,
                    )
                    if not decision.keep:
                        continue
                    seed["location"] = decision.location or seed["location"]
                    with seed_lock:
                        matched_seeds.append(seed)
                    kept_on_page += 1
                    if detail_queue is not None:
                        if self._should_skip_url(seed["url"]):
                            with seed_lock:
                                skipped_known_count += 1
                        else:
                            if checkpoint is not None:
                                checkpoint.save_candidates(
                                    self.source_name, [(canonicalize_url(seed["url"]), seed)]
                                )
                            detail_queue.put(seed)
                    elif checkpoint is not None and fetch_details and not self._should_skip_url(seed["url"]):
                        checkpoint.save_candidates(
                            self.source_name, [(canonicalize_url(seed["url"]), seed)]
                        )

                self._info(
                    f"[hellowork]   page {page_num}/{last_page}: {len(seeds)} cards, "
                    f"{new_on_page} unseen, {kept_on_page} matched filters"
                )
                if new_on_page == 0 or page_num >= last_page:
                    break
                page_num += 1

            if (
                completed_cleanly
                and fetch_details
                and checkpoint is not None
                and not keyword_override
                and not self._is_stopped()
                and not (stop_event is not None and stop_event.is_set())
            ):
                checkpoint.mark_unit_done(self.source_name, f"kw:{kw}")

        def _filter_known_seeds(seeds: list[dict[str, str]]) -> list[dict[str, str]]:
            if not (fetch_details and (self._known_described_urls or self._cached_skip_urls)):
                return seeds
            before_count = len(seeds)
            filtered = [s for s in seeds if not self._should_skip_url(s["url"])]
            skipped_existing = before_count - len(filtered)
            if skipped_existing > 0:
                self._info(
                    f"[hellowork] Skipping {skipped_existing} already-saved/cached offer(s)."
                )
            return filtered

        def _collect_listing_only(seeds: list[dict[str, str]]) -> list[JobOffer]:
            out: list[JobOffer] = []
            for seed in seeds:
                if self._is_stopped() or (jobs_limit and len(out) >= jobs_limit):
                    break
                lang = detect_language(seed["title"], default="fr")
                if accepted_langs and lang not in accepted_langs:
                    continue
                offer = JobOffer(
                    job_id=seed["job_id"],
                    source=self.source_name,
                    title=seed["title"],
                    company=seed["company"],
                    location=seed["location"],
                    contract_type=seed["contract_type"] or infer_contract_from_text(seed["title"]),
                    posted_date=seed["posted_date"],
                    url=seed["url"],
                    description="",
                    language=lang,
                    fetched_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                    content_hash="",
                    status=JobStatus.NEW.value,
                )
                out.append(offer)
                if self._on_offer is not None:
                    self._on_offer(offer)
            return out

        def _process_detail_seed(
            http: ScraplingHttpClient,
            idx: int,
            total: int,
            seed: dict[str, str],
        ) -> Optional[JobOffer]:
            canon_url = canonicalize_url(seed["url"])
            self._info(
                f"[hellowork] Fetching detail {idx}/{total}: "
                f"{seed['company']} — {seed['title']}"
            )
            try:
                det_html = http.get(seed["url"], partial_offers=collected)
            except RuntimeError as exc:
                msg = str(exc)
                if "HTTP 404" in msg or "HTTP 410" in msg:
                    self._record_outcome(canon_url, "NOT_FOUND", msg)
                    if checkpoint is not None:
                        checkpoint.mark_candidate(self.source_name, canon_url, "SKIPPED")
                    return None
                raise
            parsed = parse_detail_page(det_html, seed["url"], seed=seed)
            desc = parsed["description"]
            lang = detect_language(desc or parsed["title"], default="fr")
            detail_decision = filter_detailed_offer(
                title=parsed["title"],
                location=parsed["location"],
                address_country=str(parsed.get("address_country") or ""),
                contract_type=parsed["contract_type"],
                company=parsed["company"],
                posted_date=parsed["posted_date"],
                description=desc,
                language=lang,
                easy_apply=parsed["easy_apply"],
                years_required=parsed["years_required"],
                experience_hint=parsed["experience_hint"],
                filters=filters,
                check_keywords=False,
            )
            if not detail_decision.keep:
                if "experience" in detail_decision.reason:
                    self._info(f"[hellowork]   skipped ({detail_decision.reason})")
                self._record_outcome(canon_url, "FILTERED", detail_decision.reason)
                if checkpoint is not None:
                    checkpoint.mark_candidate(self.source_name, canon_url, "SKIPPED")
                return None
            if detail_decision.location:
                parsed["location"] = detail_decision.location

            if checkpoint is not None:
                checkpoint.mark_candidate(self.source_name, canon_url, "DONE")

            return JobOffer(
                job_id=parsed["job_id"],
                source=self.source_name,
                title=parsed["title"],
                company=parsed["company"],
                location=parsed["location"],
                contract_type=parsed["contract_type"],
                posted_date=parsed["posted_date"],
                url=parsed["url"],
                description=desc,
                language=lang,
                fetched_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                content_hash=compute_content_hash(desc) if desc else "",
                status=JobStatus.NEW.value,
                easy_apply=parsed["easy_apply"],
                years_required=parsed["years_required"],
                required_languages=parsed["required_languages"],
                language_levels=parsed["language_levels"],
            )

        if is_sequential:
            # Keep a single persistent FetcherSession across Stage A and Stage B.
            with _client_factory() as http:
                for kw in active_keywords:
                    if self._is_stopped():
                        break
                    if jobs_limit and len(matched_seeds) >= jobs_limit * 3 and not fetch_details:
                        break
                    _scan_keyword(http, kw)

                if self._is_stopped():
                    return collected

                self._info(
                    f"[hellowork] Pre-filtered {len(matched_seeds)} candidate offer(s) "
                    f"(fetch_details={fetch_details})."
                )
                matched_seeds = _filter_known_seeds(matched_seeds)

                if not fetch_details:
                    collected = _collect_listing_only(matched_seeds)
                else:
                    consecutive_errors = 0
                    for idx, seed in enumerate(matched_seeds, start=1):
                        if self._is_stopped() or (jobs_limit and len(collected) >= jobs_limit):
                            break
                        try:
                            offer = _process_detail_seed(http, idx, len(matched_seeds), seed)
                            consecutive_errors = 0
                        except ScrapingCancelledError:
                            break
                        except (HumanInterventionRequiredError, NetworkOfflineError):
                            raise
                        except Exception as exc:
                            consecutive_errors += 1
                            self._info(
                                f"[hellowork] Warning: failed to fetch detail {seed['url']} ({exc}) "
                                f"[{consecutive_errors}/5 consecutive errors]."
                            )
                            if consecutive_errors >= 5:
                                self._info(
                                    "[hellowork] Stopping detail fetch early due to persistent connection instability "
                                    "(all collected offers are preserved)."
                                )
                                break
                            continue
                        if offer is not None:
                            collected.append(offer)
                            if self._on_offer is not None:
                                self._on_offer(offer)
        else:
            # Parallel Stage A + overlapping Stage B streaming detail fetch
            search_plan = compute_concurrency_plan(
                config.scraper.concurrency,
                source_profile="search_html",
                min_delay_sec=config.scraper.min_delay_sec,
                max_delay_sec=config.scraper.max_delay_sec,
                active_sources=config.scraper.active_sources_count,
                item_count=len(active_keywords),
            )
            kw_workers = search_plan.max_workers
            if search_plan.mode == "auto" and len(active_keywords) > 1:
                self._info(
                    f"[auto-threads] hellowork search: start={search_plan.initial_workers}, "
                    f"max={search_plan.max_workers} ({search_plan.reason})"
                )

            if not fetch_details:
                if kw_workers <= 1:
                    with _client_factory("search_html") as http:
                        _scan_keyword(http, active_keywords[0])
                else:
                    kw_stop = threading.Event()
                    kw_lock = threading.Lock()
                    kw_iter = iter(active_keywords)
                    kw_blocker: list[HumanInterventionRequiredError] = []

                    def _kw_worker_list() -> None:
                        with _client_factory("search_html") as http:
                            while not (self._is_stopped() or kw_stop.is_set()):
                                with kw_lock:
                                    if self._is_stopped() or kw_stop.is_set():
                                        return
                                    kw = next(kw_iter, None)
                                if kw is None:
                                    return
                                try:
                                    _scan_keyword(http, kw, stop_event=kw_stop)
                                except ScrapingCancelledError:
                                    return
                                except HumanInterventionRequiredError as exc:
                                    with kw_lock:
                                        if not kw_blocker:
                                            kw_blocker.append(exc)
                                        kw_stop.set()
                                    return

                    with ThreadPoolExecutor(max_workers=kw_workers) as ex:
                        futures = [ex.submit(_kw_worker_list) for _ in range(kw_workers)]
                        for fut in futures:
                            fut.result()
                    if kw_blocker:
                        raise kw_blocker[0]

                if self._is_stopped():
                    return collected
                self._info(
                    f"[hellowork] Pre-filtered {len(matched_seeds)} candidate offer(s) "
                    f"(fetch_details={fetch_details})."
                )
                collected = _collect_listing_only(matched_seeds)
            else:
                detail_queue = queue.Queue()
                for pending_seed in pending_from_checkpoint:
                    detail_queue.put(pending_seed)
                kw_stop = threading.Event()
                kw_lock = threading.Lock()
                kw_iter = iter(active_keywords)
                kw_blocker = []
                kw_offline: list[NetworkOfflineError] = []

                detail_plan = compute_concurrency_plan(
                    config.scraper.concurrency,
                    source_profile="single_host_html",
                    min_delay_sec=config.scraper.min_delay_sec,
                    max_delay_sec=config.scraper.max_delay_sec,
                    active_sources=config.scraper.active_sources_count,
                    jobs_limit=jobs_limit,
                )
                if detail_plan.mode == "auto":
                    self._info(
                        f"[auto-threads] hellowork: start={detail_plan.initial_workers}, "
                        f"max={detail_plan.max_workers} ({detail_plan.reason})"
                    )
                controller = AdaptiveConcurrencyController(
                    detail_plan,
                    log_fn=self._info,
                    source_label=self.source_name,
                )

                detail_result: list[JobOffer] = []
                detail_blocker: list[HumanInterventionRequiredError] = []
                detail_offline: list[NetworkOfflineError] = []
                detail_other_exc: list[BaseException] = []

                def _detail_runner() -> None:
                    try:
                        offers_out = run_streaming_detail_fetch(
                            detail_queue,  # type: ignore[arg-type]
                            jobs_limit=jobs_limit,
                            client_factory=lambda: _client_factory("single_host_html"),
                            process_item=_process_detail_seed,
                            on_offer=self._on_offer,
                            log_fn=self._info,
                            source_label=self.source_name,
                            stop_event=self._stop_event,
                            controller=controller,
                            on_limit_reached=kw_stop.set,
                            total_hint_fn=lambda: len(matched_seeds) - skipped_known_count,
                        )
                        detail_result.extend(offers_out)
                    except NetworkOfflineError as exc:
                        detail_offline.append(exc)
                        kw_stop.set()
                    except HumanInterventionRequiredError as exc:
                        detail_blocker.append(exc)
                        kw_stop.set()
                    except BaseException as exc:
                        detail_other_exc.append(exc)
                        kw_stop.set()

                detail_thread = threading.Thread(
                    target=_detail_runner,
                    name="hellowork-detail-stream",
                    daemon=True,
                )
                detail_thread.start()

                try:
                    if not active_keywords:
                        pass
                    elif kw_workers <= 1:
                        with _client_factory("search_html") as http:
                            try:
                                _scan_keyword(http, active_keywords[0], stop_event=kw_stop)
                            except NetworkOfflineError as exc:
                                kw_offline.append(exc)
                                kw_stop.set()
                            except HumanInterventionRequiredError as exc:
                                kw_blocker.append(exc)
                                kw_stop.set()
                    else:
                        def _kw_worker_stream() -> None:
                            with _client_factory("search_html") as http:
                                while not (self._is_stopped() or kw_stop.is_set()):
                                    with kw_lock:
                                        if self._is_stopped() or kw_stop.is_set():
                                            return
                                        kw = next(kw_iter, None)
                                    if kw is None:
                                        return
                                    try:
                                        _scan_keyword(http, kw, stop_event=kw_stop)
                                    except ScrapingCancelledError:
                                        return
                                    except NetworkOfflineError as exc:
                                        with kw_lock:
                                            if not kw_offline:
                                                kw_offline.append(exc)
                                            kw_stop.set()
                                        return
                                    except HumanInterventionRequiredError as exc:
                                        with kw_lock:
                                            if not kw_blocker:
                                                kw_blocker.append(exc)
                                            kw_stop.set()
                                        return

                        with ThreadPoolExecutor(max_workers=kw_workers) as ex:
                            futures = [ex.submit(_kw_worker_stream) for _ in range(kw_workers)]
                            for fut in futures:
                                fut.result()
                finally:
                    detail_queue.put(None)
                    detail_thread.join()

                collected = detail_result
                if skipped_known_count > 0:
                    self._info(
                        f"[hellowork] Skipping {skipped_known_count} already-saved/cached offer(s)."
                    )
                self._info(
                    f"[hellowork] Pre-filtered {len(matched_seeds)} candidate offer(s) "
                    f"(fetch_details={fetch_details})."
                )
                if detail_other_exc:
                    raise detail_other_exc[0]
                if detail_offline:
                    raise detail_offline[0]
                if kw_offline:
                    kw_offline[0].partial_offers = collected
                    raise kw_offline[0]
                if detail_blocker:
                    raise detail_blocker[0]
                if kw_blocker:
                    kw_blocker[0].partial_offers = collected
                    raise kw_blocker[0]

        self._info(f"[hellowork] Total collected: {len(collected)} France entry-level offer(s).")
        return collected
