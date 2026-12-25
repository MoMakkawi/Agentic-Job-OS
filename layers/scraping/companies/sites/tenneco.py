"""Tenneco Automotive France direct career-site scraper (https://jobs.tenneco.com/, SuccessFactors RMK)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.successfactors import SuccessFactorsCompanyScraper
from layers.scraping.companies.models import CompanyMeta


class TennecoScraper(SuccessFactorsCompanyScraper):
    """Tenneco careers scraper inheriting the reusable SAP SuccessFactors RMK adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="tenneco",
        name="Tenneco",
        careers_url="https://jobs.tenneco.com/?locale=fr_FR",
        adapter="successfactors",
        base_url="https://jobs.tenneco.com",
        domain="tenneco.com",
        default_location="France",
        detail_profile="single_host_html",
        request_headers="browser",
    )

    page_size: int = 25
    locale: str = "fr_FR"
