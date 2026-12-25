"""Adient direct career-site scraper (https://www.adient.com/careers/, Workday CXS)."""

from __future__ import annotations

import re
from typing import ClassVar

from layers.scraping.companies.adapters.workday import WorkdayCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing

_ADIENT_PREFIX_RE = re.compile(r"^Adient\s+", re.IGNORECASE)


def clean_adient_location(raw_location: str) -> str:
    """Clean Adient Workday location strings.

    Examples:
        'France,Strasbourg' -> 'Strasbourg, France'
        'France, Paris' -> 'Paris, France'
        'Adient France' -> 'France'
        'Adient Strasbourg, France' -> 'Strasbourg, France'
        'Germany,Rastatt' -> 'Germany, Rastatt'
        'Plymouth, MI' -> 'Plymouth, MI'
    """
    raw = (raw_location or "").strip()
    if not raw:
        return ""

    cleaned = _ADIENT_PREFIX_RE.sub("", raw).strip(" -,")
    if not cleaned:
        return raw

    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if len(parts) == 2:
        first, second = parts
        if first.lower() == "france":
            return f"{second}, France"
        return f"{first}, {second}"
    return ", ".join(parts)


class AdientScraper(WorkdayCompanyScraper):
    """Adient careers scraper inheriting the reusable Workday CXS adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="adient",
        name="Adient",
        careers_url="https://www.adient.com/careers/",
        adapter="workday",
        base_url="https://adient.wd3.myworkdayjobs.com",
        domain="adient.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    tenant: str = "adient"
    site: str = "External"
    page_size: int = 20

    def normalize_location(
        self,
        raw_location: str,
        all_locations: tuple[str, ...] = (),
    ) -> str:
        cleaned = clean_adient_location(raw_location)
        if cleaned:
            return cleaned
        for alt in all_locations:
            alt_clean = clean_adient_location(alt)
            if alt_clean:
                return alt_clean
        return ""

    def build_job_id(self, listing: RawListing) -> str:
        return f"adient-{listing.external_id}" if listing.external_id else ""
