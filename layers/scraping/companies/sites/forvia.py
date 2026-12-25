"""Forvia direct career-site scraper (https://jobs.faurecia.com/careers, Eightfold AI)."""

from __future__ import annotations

import re
from typing import ClassVar

from layers.scraping.companies.adapters.eightfold import EightfoldCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing

_ISO_SUBDIVISION_RE = re.compile(r"^[A-Z]{2}-[A-Z0-9]{1,3}$", re.IGNORECASE)
_FORVIA_FACILITY_SUFFIX_RE = re.compile(
    r"(?:\s+(?:TECH\s+CENTER|FIS\s+R&D|R&D|TECHNO|HQ|FAS|FCM|FCE|FIS))+$",
    re.IGNORECASE,
)


def clean_forvia_location(raw_location: str) -> str:
    """Clean Forvia Eightfold location strings (e.g. 'NANTERRE HQ,FR-J,France' -> 'Nanterre, France')."""
    raw = (raw_location or "").strip()
    if not raw:
        return ""

    parts = [p.strip() for p in raw.split(",") if p.strip()]
    filtered = [p for p in parts if not _ISO_SUBDIVISION_RE.match(p)]
    if not filtered:
        return raw

    city_raw = _FORVIA_FACILITY_SUFFIX_RE.sub("", filtered[0]).strip(" -")
    city = city_raw.title() if city_raw else filtered[0].title()

    if len(filtered) == 1:
        return city

    country = filtered[-1].strip()
    if country.lower() == "france":
        if city.lower() == "france":
            return "France"
        return f"{city}, France"
    return f"{city}, {country.title()}" if country.isupper() else f"{city}, {country}"


class ForviaScraper(EightfoldCompanyScraper):
    """Forvia careers scraper inheriting the reusable Eightfold AI adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="forvia",
        name="Forvia",
        careers_url="https://jobs.faurecia.com/careers",
        adapter="eightfold",
        base_url="https://jobs.faurecia.com",
        domain="faurecia.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    def normalize_location(
        self,
        raw_location: str,
        all_locations: tuple[str, ...] = (),
    ) -> str:
        cleaned = clean_forvia_location(raw_location)
        if cleaned:
            return cleaned
        for alt in all_locations:
            alt_clean = clean_forvia_location(alt)
            if alt_clean:
                return alt_clean
        return ""

    def build_job_id(self, listing: RawListing) -> str:
        req_id = str(listing.extra.get("ats_job_id") or "").strip()
        suffix = req_id or listing.external_id
        return f"forvia-{suffix}" if suffix else ""
