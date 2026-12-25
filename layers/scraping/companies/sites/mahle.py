"""MAHLE France direct career-site scraper (https://careers.mahle.com/, SuccessFactors RMK)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.successfactors import SuccessFactorsCompanyScraper
from layers.scraping.companies.models import CompanyMeta


class MahleScraper(SuccessFactorsCompanyScraper):
    """MAHLE careers scraper inheriting the reusable SAP SuccessFactors RMK adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="mahle",
        name="MAHLE",
        careers_url="https://www.jobs.mahle.com/france/fr/",
        adapter="successfactors",
        base_url="https://careers.mahle.com",
        domain="mahle.com",
        default_location="France",
        detail_profile="single_host_html",
        request_headers="browser",
    )

    page_size: int = 25
    locale: str = "fr_FR"
