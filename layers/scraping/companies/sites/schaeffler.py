"""Schaeffler France direct career-site scraper (https://jobs.schaeffler.com/, SuccessFactors RMK)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.successfactors import (
    SuccessFactorsCompanyScraper,
    clean_successfactors_location,
)
from layers.scraping.companies.models import CompanyMeta


class SchaefflerScraper(SuccessFactorsCompanyScraper):
    """Schaeffler careers scraper inheriting the reusable SAP SuccessFactors RMK adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="schaeffler",
        name="Schaeffler",
        careers_url="https://www.schaeffler.com/en/careers/",
        adapter="successfactors",
        base_url="https://jobs.schaeffler.com",
        domain="schaeffler.com",
        default_location="France",
        detail_profile="single_host_html",
        request_headers="browser",
    )

    page_size: int = 25
    locale: str = "en_US"

    def normalize_location(
        self,
        raw_location: str,
        all_locations: tuple[str, ...] = (),
    ) -> str:
        cleaned = clean_successfactors_location(raw_location)
        if cleaned:
            return cleaned
        for alt in all_locations:
            alt_clean = clean_successfactors_location(alt)
            if alt_clean:
                return alt_clean
        # Schaeffler omits span.jobLocation in tr.data-row even under optionsFacetsDD_country=FR.
        return "France"
