"""Reusable Lever direct-company adapter (e.g. Verkor / jobs.lever.co/verkor)."""

from __future__ import annotations

import threading
from typing import Any, Callable, Iterator, Optional
from urllib.parse import quote

from layers.scraping.utils.dedup import canonicalize_url
from layers.scraping.utils.geo import infer_contract_from_text
from shared.models import SearchConfig
from layers.scraping.base import ScraplingHttpClient, html_to_clean_text, normalize_iso_date
from layers.scraping.companies.base import BaseCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing

_LEVER_CONTRACT_MAP: tuple[tuple[str, str], ...] = (
    ("full-time", "CDI"),
    ("full time", "CDI"),
    ("permanent", "CDI"),
    ("cdi", "CDI"),
    ("fixed", "CDD"),
    ("temporary", "CDD"),
    ("contract", "CDD"),
    ("cdd", "CDD"),
    ("intern", "Stage"),
    ("stage", "Stage"),
    ("apprentice", "Alternance"),
    ("alternance", "Alternance"),
)


def build_lever_list_url(lever_slug: str) -> str:
    """Build the Lever public postings JSON API URL."""
    encoded = quote((lever_slug or "").strip(), safe="")
    return f"https://api.lever.co/v0/postings/{encoded}?mode=json"


def normalize_lever_contract(raw_commitment: str, title: str = "") -> str:
    """Resolve contract type, checking title cues before Lever commitment labels."""
    inferred = infer_contract_from_text(title)
    if inferred:
        return inferred
    low = (raw_commitment or "").strip().lower()
    if not low:
        return ""
    for needle, label in _LEVER_CONTRACT_MAP:
        if needle in low:
            return label
    return ""


def parse_lever_listing(item: dict[str, Any], meta: CompanyMeta) -> Optional[RawListing]:
    """Convert one Lever API posting object into a typed RawListing with inline description."""
    if not isinstance(item, dict):
        return None
    external_id = str(item.get("id") or "").strip()
    title = str(item.get("text") or "").strip()
    raw_url = str(item.get("hostedUrl") or item.get("applyUrl") or "").strip()
    url = canonicalize_url(raw_url)
    if not external_id or not title or not url:
        return None

    cats = item.get("categories") if isinstance(item.get("categories"), dict) else {}
    location = str(cats.get("location") or "").strip()
    country = str(item.get("country") or "").strip().upper()
    if country == "FR":
        if not location:
            location = "France"
        elif "france" not in location.lower():
            location = f"{location}, France"

    raw_all_locs = cats.get("allLocations")
    all_locs = (
        tuple(str(loc).strip() for loc in raw_all_locs if str(loc).strip())
        if isinstance(raw_all_locs, list)
        else ()
    )

    desc_parts: list[str] = []
    if item.get("descriptionPlain"):
        desc_parts.append(str(item["descriptionPlain"]).strip())
    elif item.get("description"):
        desc_parts.append(html_to_clean_text(str(item["description"]), unescape=True))
    for lst in item.get("lists") or []:
        if isinstance(lst, dict):
            heading = str(lst.get("text") or "").strip()
            content = html_to_clean_text(str(lst.get("content") or ""), unescape=True)
            if heading or content:
                desc_parts.append(f"{heading}\n{content}".strip())
    if item.get("additionalPlain"):
        desc_parts.append(str(item["additionalPlain"]).strip())
    elif item.get("additional"):
        desc_parts.append(html_to_clean_text(str(item["additional"]), unescape=True))

    return RawListing(
        external_id=external_id,
        title=title,
        url=url,
        location=location,
        all_locations=all_locs,
        contract_type=normalize_lever_contract(str(cats.get("commitment") or ""), title),
        posted_date=normalize_iso_date(item.get("createdAt")),
        department=str(cats.get("department") or cats.get("team") or "").strip(),
        work_mode=str(item.get("workplaceType") or "").strip(),
        description="\n\n".join(p for p in desc_parts if p).strip(),
        apply_url=str(item.get("applyUrl") or "").strip(),
    )


class LeverCompanyScraper(BaseCompanyScraper):
    """Reusable direct-company adapter for career portals backed by Lever."""

    lever_slug: str = ""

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
        if not self.lever_slug:
            raise ValueError(f"Lever site '{self.meta.slug}' requires lever_slug.")
        log = log_fn or (lambda msg: print(msg))
        payload = client.get_json(build_lever_list_url(self.lever_slug))
        if not isinstance(payload, list):
            return
        log(f"[company:{self.meta.slug}] API: fetched {len(payload)} listing(s).")
        for item in payload:
            if stop_event is not None and stop_event.is_set():
                return
            listing = parse_lever_listing(item, self.meta)
            if listing is not None:
                yield listing
