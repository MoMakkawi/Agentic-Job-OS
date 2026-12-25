"""PHINIA direct career-site scraper (https://www.phinia.com/careers, Workday CXS)."""

from __future__ import annotations

import re
from typing import ClassVar

from layers.scraping.companies.adapters.workday import WorkdayCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing

_DASH_FRANCE_RE = re.compile(r"\s*-\s*France\s*$", re.IGNORECASE)


def clean_phinia_location(raw_location: str) -> str:
    """Clean PHINIA Workday location strings.

    Examples:
        'Blois,  Plant,  PS  - France' -> 'Blois, France'
        'Cergy - France' -> 'Cergy, France'
        'Blois - France' -> 'Blois, France'
    """
    raw = " ".join((raw_location or "").split()).strip()
    if not raw:
        return ""
    if _DASH_FRANCE_RE.search(raw):
        left = _DASH_FRANCE_RE.sub("", raw).strip(" ,-")
        city = left.split(",", 1)[0].strip() if left else ""
        return f"{city}, France" if city else "France"
    return raw


class PhiniaScraper(WorkdayCompanyScraper):
    """PHINIA careers scraper inheriting the reusable Workday CXS adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="phinia",
        name="PHINIA",
        careers_url="https://www.phinia.com/careers",
        adapter="workday",
        base_url="https://phinia.wd5.myworkdayjobs.com",
        domain="phinia.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    tenant: str = "phinia"
    site: str = "PHINIA_Careers"
    page_size: int = 20

    def normalize_location(
        self,
        raw_location: str,
        all_locations: tuple[str, ...] = (),
    ) -> str:
        cleaned = clean_phinia_location(raw_location)
        if cleaned:
            return cleaned
        for alt in all_locations:
            alt_clean = clean_phinia_location(alt)
            if alt_clean:
                return alt_clean
        return ""

    def build_job_id(self, listing: RawListing) -> str:
        return f"phinia-{listing.external_id}" if listing.external_id else ""
