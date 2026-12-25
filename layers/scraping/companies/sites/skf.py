"""SKF France direct career-site scraper (SuccessFactors RMK)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.successfactors import SuccessFactorsCompanyScraper
from layers.scraping.companies.models import CompanyMeta


class SkfScraper(SuccessFactorsCompanyScraper):
    """SKF careers scraper inheriting the reusable SAP SuccessFactors RMK adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="skf",
        name="SKF",
        careers_url="https://career.skf.com/?locale=fr_FR",
        adapter="successfactors",
        base_url="https://career.skf.com",
        domain="skf.com",
        default_location="France",
        detail_profile="single_host_html",
        request_headers="browser",
    )

    page_size: int = 25
    locale: str = "fr_FR"
