"""Marelli direct career-site scraper (https://www.marelli.com/en/careers.html, SuccessFactors RMK Tile View)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.successfactors import SuccessFactorsCompanyScraper
from layers.scraping.companies.models import CompanyMeta


class MarelliScraper(SuccessFactorsCompanyScraper):
    """Marelli careers scraper inheriting the reusable SAP SuccessFactors RMK adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="marelli",
        name="Marelli",
        careers_url="https://www.marelli.com/en/careers.html",
        adapter="successfactors",
        base_url="https://jobs.marelli.com",
        domain="marelli.com",
        default_location="France",
        detail_profile="single_host_html",
        request_headers="browser",
    )

    page_size: int = 15
    locale: str = "en_US"
