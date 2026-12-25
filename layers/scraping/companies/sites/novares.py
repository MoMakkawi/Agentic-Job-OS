"""NOVARES Group direct career-site scraper (https://careers.novaresteam.com/, SuccessFactors RMK)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.successfactors import SuccessFactorsCompanyScraper
from layers.scraping.companies.models import CompanyMeta


class NovaresScraper(SuccessFactorsCompanyScraper):
    """NOVARES careers scraper inheriting the reusable SAP SuccessFactors RMK adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="novares",
        name="NOVARES",
        careers_url="https://careers.novaresteam.com/?locale=fr_FR",
        adapter="successfactors",
        base_url="https://careers.novaresteam.com",
        domain="novaresteam.com",
        default_location="France",
        detail_profile="single_host_html",
        request_headers="browser",
    )

    page_size: int = 25
    locale: str = "fr_FR"
