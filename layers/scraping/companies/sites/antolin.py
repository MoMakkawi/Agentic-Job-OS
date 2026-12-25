"""Antolin direct career-site scraper (https://careers.antolin.com/, SAP SuccessFactors RMK)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.successfactors import SuccessFactorsCompanyScraper
from layers.scraping.companies.models import CompanyMeta


class AntolinScraper(SuccessFactorsCompanyScraper):
    """Antolin careers scraper inheriting the reusable SAP SuccessFactors RMK adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="antolin",
        name="Antolin",
        careers_url="https://careers.antolin.com/",
        adapter="successfactors",
        base_url="https://careers.antolin.com",
        domain="antolin.com",
        default_location="France",
        detail_profile="single_host_html",
        request_headers="browser",
    )

    page_size: int = 25
    locale: str = "en_US"
