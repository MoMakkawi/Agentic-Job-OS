"""Constellium direct career-site scraper (SuccessFactors RMK)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.successfactors import SuccessFactorsCompanyScraper
from layers.scraping.companies.models import CompanyMeta


class ConstelliumScraper(SuccessFactorsCompanyScraper):
    """Constellium careers scraper inheriting the reusable SAP SuccessFactors RMK adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="constellium",
        name="Constellium",
        careers_url="https://jobs.constellium.com/",
        adapter="successfactors",
        base_url="https://jobs.constellium.com",
        domain="constellium.com",
        default_location="France",
        detail_profile="single_host_html",
        request_headers="browser",
    )

    page_size: int = 25
    locale: str = "fr_FR"
