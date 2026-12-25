"""Valeo direct career-site scraper (https://www.valeo.com/en/careers/, Workday CXS)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.utils.geo import has_foreign_marker
from layers.scraping.companies.adapters.workday import WorkdayCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing


def clean_valeo_location(raw_location: str) -> str:
    """Append ', France' to bare French city names returned by Valeo's France facet.

    Examples:
        'Étaples' -> 'Étaples, France'
        'Châtellerault' -> 'Châtellerault, France'
        'Munich' -> 'Munich'
        'Paris, France' -> 'Paris, France'
    """
    raw = " ".join((raw_location or "").split()).strip()
    if not raw:
        return ""
    if "," in raw or "france" in raw.lower():
        return raw
    if not has_foreign_marker(raw, strict_short_codes=True):
        return f"{raw}, France"
    return raw


class ValeoScraper(WorkdayCompanyScraper):
    """Valeo careers scraper inheriting the reusable Workday CXS adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="valeo",
        name="Valeo",
        careers_url="https://www.valeo.com/en/careers/",
        adapter="workday",
        base_url="https://valeo.wd3.myworkdayjobs.com",
        domain="valeo.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    tenant: str = "valeo"
    site: str = "valeo_jobs"
    page_size: int = 20

    def normalize_location(
        self,
        raw_location: str,
        all_locations: tuple[str, ...] = (),
    ) -> str:
        cleaned = clean_valeo_location(raw_location)
        if cleaned:
            return cleaned
        for alt in all_locations:
            alt_clean = clean_valeo_location(alt)
            if alt_clean:
                return alt_clean
        return ""

    def build_job_id(self, listing: RawListing) -> str:
        return f"valeo-{listing.external_id}" if listing.external_id else ""
